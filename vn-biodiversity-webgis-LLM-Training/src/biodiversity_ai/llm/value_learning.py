"""Observable, deterministic learnability checks on TRAIN only."""

import random
from copy import deepcopy
import hashlib


def reading_curriculum(training_rows, tokenizer, context, seed=3407):
    """Select existing TRAIN targets; never shorten QA references or use eval rows."""
    from biodiversity_ai.llm.instruction_data import encode_example
    from biodiversity_ai.llm.source_context import input_view
    from biodiversity_ai.llm.grounded_sources import source_response

    buckets = {"reading_copy": [], "reading_direct": []}
    for row in training_rows:
        if row.get("partition") != "train" or row.get("training_permitted") is not True:
            raise ValueError("Curriculum can only select permitted TRAIN rows")
        kind = row.get("kind")
        if kind not in ("copy_sentence", "direct") or row["expected_refusal"]:
            continue
        view = input_view(row)
        target = tokenizer.encode(" " + row["approved_answer"].strip(), add_special_tokens=False).ids
        if (len(view.get("evidence", [])) != 1 or view.get("history") or len(target) + 1 > 64
                or encode_example({**view, "approved_answer": row["approved_answer"]}, tokenizer, context) is None
                or not source_response(row["approved_answer"], view["evidence"], view["question"], view.get("history", []))["accepted"]):
            continue
        buckets["reading_copy" if kind == "copy_sentence" else "reading_direct"].append(row)

    result, used = {}, set()
    for pool, quota in (("reading_copy", 32), ("reading_direct", 24)):
        groups = {}
        for row in buckets[pool]:
            groups.setdefault(row.get("section", "unknown"), []).append(row)
        for rows in groups.values():
            rows.sort(key=lambda r: hashlib.sha256(f"{seed}:{r['example_id']}".encode()).hexdigest())
        selected = []
        while len(selected) < quota:
            progress = False
            for section in sorted(groups):
                rows = groups[section]
                while rows and rows[0].get("parent_example_id", rows[0]["example_id"]) in used:
                    rows.pop(0)
                if rows and len(selected) < quota:
                    row = rows.pop(0)
                    used.add(row.get("parent_example_id", row["example_id"]))
                    selected.append(deepcopy(row))
                    progress = True
            if not progress:
                raise ValueError(f"Insufficient distinct real-source training examples: {pool}")
        result[pool] = selected
    return result


def training_phase(step, budget):
    if budget.get("curriculum_stage_steps"):
        size = budget["curriculum_stage_steps"]
        for index, name in enumerate(("reading_copy", "reading_direct", "train_probe")):
            if step <= (index + 1) * size:
                return name, step - index * size
    return ("train_probe", step) if step <= budget["warmup_steps"] else ("train", step)


def stage_learned(report):
    """A TRAIN sanity check, never a quality or checkpoint-promotion metric."""
    positive, refusal = report["raw"]["answerable"], report["raw"]["refusal"]
    return (positive["cases"] > 0 and positive["rate"] is not None and positive["rate"] >= 0.5
            and (refusal["cases"] == 0 or refusal["rate"] is not None and refusal["rate"] >= 0.75))


def probe_batch(rows, step, batch_size=8, seed=3407):
    """A shuffled full pass before any example is visited again."""
    if not rows or step < 1 or batch_size < 1:
        raise ValueError("Nonempty probe and positive step/batch size required")
    if any(r.get("partition") != "train" or r.get("training_permitted") is not True for r in rows):
        raise ValueError("Learnability updates require permitted TRAIN records")
    chosen = []
    for position in range((step - 1) * batch_size, step * batch_size):
        epoch, offset = divmod(position, len(rows))
        order = list(range(len(rows)))
        random.Random(seed + epoch).shuffle(order)
        chosen.append(rows[order[offset]])
    return chosen


def teacher_forced_diagnostics(model, tokenizer, encoded, pad, device):
    """Gold-prefix accuracy is diagnostic, never counted as generated QA success."""
    import torch
    from torch.nn import functional as F
    from biodiversity_ai.llm.instruction_training import batch_tensors

    was_training = model.training
    model.eval()
    rows = []
    eos = tokenizer.token_to_id("<eos>")
    try:
        with torch.inference_mode():
            for row in encoded:
                x, y = batch_tensors([row], pad, device)
                logits, _ = model(x)
                if not torch.isfinite(logits).all():
                    raise ValueError("Non-finite teacher-forced logits")
                mask = y[0] != -100
                gold = y[0, mask]
                values = logits[0, mask].float()
                predicted = values.argmax(-1)
                correct = predicted == gold
                wrong = (~correct).nonzero().flatten()
                first = int(wrong[0]) if len(wrong) else None
                rows.append({"example_id": row["example_id"], "expected_refusal": row["expected_refusal"],
                    "tokens": len(gold), "correct_tokens": int(correct.sum()),
                    "nll": float(F.cross_entropy(values, gold)), "first_token_correct": bool(correct[0]),
                    "eos_correct": bool(correct[-1]) if int(gold[-1]) == eos else False,
                    "first_wrong_answer_token": first,
                    "first_wrong_expected_id": int(gold[first]) if first is not None else None,
                    "first_wrong_predicted_id": int(predicted[first]) if first is not None else None,
                    "all_gold_prefix_tokens_correct": bool(correct.all())})
    finally:
        model.train(was_training)
    result = {"diagnostic_only": True, "not_free_generation_accuracy": True, "rows": rows}
    for name, subset in (("answerable", [r for r in rows if not r["expected_refusal"]]),
                         ("refusal", [r for r in rows if r["expected_refusal"]])):
        count = sum(r["tokens"] for r in subset)
        result[name] = {"cases": len(subset), "tokens": count,
            "nll": sum(r["nll"] * r["tokens"] for r in subset) / count if count else None,
            "token_accuracy": sum(r["correct_tokens"] for r in subset) / count if count else None,
            "first_token_correct": sum(r["first_token_correct"] for r in subset),
            "eos_correct": sum(r["eos_correct"] for r in subset)}
    return result


def gradient_diagnostics(model):
    """Observe every Transformer block, not only the total clipped norm."""
    import torch
    groups = {}
    for name, parameter in model.named_parameters():
        if parameter.grad is None:
            raise ValueError(f"Trainable parameter disconnected from loss: {name}")
        if not torch.isfinite(parameter.grad).all():
            raise ValueError(f"Non-finite gradient: {name}")
        group = ".".join(name.split(".")[:2]) if name.startswith("blocks.") else name.split(".")[0]
        groups[group] = groups.get(group, 0.0) + float(parameter.grad.detach().float().square().sum())
    norms = {name: value ** 0.5 for name, value in groups.items()}
    if not any(value > 0 for value in norms.values()):
        raise ValueError("All parameter gradients are zero")
    return norms
