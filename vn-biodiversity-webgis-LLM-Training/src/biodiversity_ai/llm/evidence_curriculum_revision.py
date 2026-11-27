"""One bounded revision of the frozen curriculum baseline; no automatic release."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import random
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.evidence_curriculum import development_probe, encode_loss_rows, predict, write_json, write_rows
from biodiversity_ai.llm.evidence_curriculum_data import score_answer, summarize, validate_partitions
from biodiversity_ai.llm.evidence_reading import reading_cases, summarize_reading
from biodiversity_ai.llm.instruction_data import encode_example, read_jsonl
from biodiversity_ai.llm.small_learning_data import PROTECTED_DEVELOPMENT_SHA256
from biodiversity_ai.llm.training_data import file_hash, records_hash
from biodiversity_ai.llm.evidence_value_focus import (
    VERSION as VALUE_VERSION, batch_weights, encode_focused, focused_loss, has_pair_gain,
)

CONVERSATION_KINDS = ("followup", "history_switch", "explicit_switch", "updated_evidence")
REFUSAL_KINDS = ("no_evidence", "wrong_entity", "wrong_section", "ambiguous")


def content_metrics(predictions):
    return {"answerable_cases": sum(not r["expected_refusal"] for r in predictions),
            "answerable_pass": sum(not r["expected_refusal"] and r["score"]["task_pass"] for r in predictions),
            "conversation_pass": sum(r["kind"] in CONVERSATION_KINDS and r["score"]["task_pass"] for r in predictions),
            "refusal_cases": sum(r["expected_refusal"] for r in predictions),
            "refusal_pass": sum(r["expected_refusal"] and r["score"]["task_pass"] for r in predictions)}


def rank_revision(predictions, loss):
    if not math.isfinite(loss):
        raise ValueError("Non-finite development loss")
    metrics = content_metrics(predictions)
    return (metrics["answerable_pass"], metrics["conversation_pass"], summarize(predictions)["pairs_passed"],
            metrics["refusal_pass"], -loss)


def eligible_revision(predictions, baseline, step, minimum_step, exposure):
    metrics, parent = content_metrics(predictions), content_metrics(baseline)
    return (step >= minimum_step and all(exposure.get(k, 0) > 0 for k in CONVERSATION_KINDS)
            and metrics["answerable_pass"] > parent["answerable_pass"]
            and metrics["conversation_pass"] >= parent["conversation_pass"]
            and metrics["refusal_pass"] >= parent["refusal_pass"])


def index_train_pairs(rows):
    pairs = {}
    if any(r["partition"] != "train" or not r["training_permitted"] for r in rows):
        raise ValueError("Pair training may only use train records")
    for row in rows:
        if row.get("pair_id") and not row["expected_refusal"]:
            pairs.setdefault(row["pair_id"], []).append(row)
    if not pairs or any(len(pair) != 2 for pair in pairs.values()):
        raise ValueError("Require complete two-example training pairs")
    for pair in pairs.values():
        if any(score_answer(row, other["expected_answer"])["task_pass"]
               for row, other in ((pair[0], pair[1]), (pair[1], pair[0]))):
            raise ValueError("Counterfactual negative is not actually wrong")
    return pairs


def balanced_batch(rows, pairs, step, seed, batch_size=8):
    if batch_size < 6 or any(r["partition"] != "train" or not r["training_permitted"] for r in rows):
        raise ValueError("Require batch size >= 6 and permitted training data")
    rng = random.Random(seed + step)
    chosen = []
    pair_keys = sorted(pairs)
    count = min(max(1, batch_size // 4), len(pair_keys))
    for key in rng.sample(pair_keys, count):
        chosen.extend(pairs[key])
    for offset in range(max(2, batch_size // 4)):
        kind = CONVERSATION_KINDS[(step + offset) % len(CONVERSATION_KINDS)]
        bucket = [r for r in rows if r["kind"] == kind and r["example_id"] not in {c["example_id"] for c in chosen}]
        if not bucket:
            raise ValueError(f"Missing training family: {kind}")
        chosen.append(rng.choice(bucket))
    for offset in range(max(1, batch_size // 8)):
        kind = REFUSAL_KINDS[(step + offset) % len(REFUSAL_KINDS)]
        bucket = [r for r in rows if r["kind"] == kind and r["example_id"] not in {c["example_id"] for c in chosen}]
        if not bucket:
            raise ValueError(f"Missing refusal training family: {kind}")
        chosen.append(rng.choice(bucket))
    remaining = [r for r in rows if not r["expected_refusal"] and r["example_id"] not in {c["example_id"] for c in chosen}]
    if len(chosen) > batch_size or len(remaining) < batch_size - len(chosen):
        raise ValueError("Dataset too small for balanced batch")
    chosen += rng.sample(remaining, batch_size - len(chosen))
    rng.shuffle(chosen)
    return chosen


def wrong_targets(chosen, pairs, tokenizer, context):
    positions, wrong = [], []
    for position, row in enumerate(chosen):
        if not row.get("pair_id") or row["expected_refusal"]:
            continue
        other = next(r for r in pairs[row["pair_id"]] if r["example_id"] != row["example_id"])
        negative = {**row, "approved_answer": other["expected_answer"]}
        encoded = encode_example(negative, tokenizer, context)
        if encoded is None:
            raise ValueError(f"Counterfactual target exceeds context: {row['example_id']}")
        positions.append(position)
        wrong.append(encoded)
    return positions, wrong


def value_balanced_batch(rows, pairs, step, seed, batch_size=8, warmup_steps=200):
    """Start with short value pairs; retain conversation and refusal every batch."""
    rng = random.Random(seed + step + 117)
    value_keys = [key for key, pair in pairs.items() if all(r.get("training_origin") == VALUE_VERSION for r in pair)]
    direct_value_keys = [key for key in value_keys if all(r["kind"] == "direct" for r in pairs[key])]
    base_keys = [key for key, pair in pairs.items() if all(r.get("training_origin") != VALUE_VERSION for r in pair)]
    if len(direct_value_keys) < 2 or not base_keys or batch_size != 8:
        raise ValueError("Value-focused batches require short/base pairs and batch size 8")
    chosen_keys = rng.sample(direct_value_keys, 2) if step <= warmup_steps else [rng.choice(value_keys), rng.choice(base_keys)]
    return balanced_batch(rows, {key: pairs[key] for key in chosen_keys}, step, seed, batch_size)


def weighted_wrong_targets(chosen, pairs, tokenizer, context, config):
    positions, wrong = [], []
    for position, row in enumerate(chosen):
        if not row.get("pair_id") or row["expected_refusal"]:
            continue
        other = next(r for r in pairs[row["pair_id"]] if r["example_id"] != row["example_id"])
        negative = {**row, "approved_answer": other["expected_answer"],
                    "required_spans": other["required_spans"], "required_citations": other["required_citations"]}
        positions.append(position)
        wrong.append(encode_focused(negative, tokenizer, context, config["value_weight"], config["citation_weight"]))
    return positions, wrong


def per_example_nll(logits, labels):
    import torch.nn.functional as F
    valid = labels != -100
    losses = F.cross_entropy(logits.transpose(1, 2), labels, ignore_index=-100, reduction="none")
    counts = valid.sum(dim=1)
    if (counts == 0).any():
        raise ValueError("Every example requires supervised answer tokens")
    return losses.sum(dim=1) / counts


def margin_loss(correct_nll, wrong_nll, margin):
    import torch
    return torch.relu(margin + correct_nll - wrong_nll).mean()


def verify_bundle(root):
    value_mode = (root / "evidence-value-sft-manifest.json").is_file()
    name = "evidence-value-sft-manifest.json" if value_mode else "evidence-curriculum-revision-manifest.json"
    manifest = json.loads((root / name).read_text(encoding="utf-8"))
    expected_type = "evidence_value_sft_v1" if value_mode else "evidence_curriculum_revision_v1"
    if manifest.get("run_type") != expected_type:
        raise ValueError("Wrong revision bundle")
    for name, expected in manifest["files_sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path) != expected:
            raise ValueError(f"Bundle changed: {name}")
    data = {part: list(read_jsonl(root / f"curriculum/{part}.jsonl")) for part in ("train", "validation", "assessment")}
    if validate_partitions(data) != manifest["data_audit"]:
        raise ValueError("The standard curriculum snapshot changed")
    if value_mode:
        base = {**data, "train": [r for r in data["train"] if r.get("training_origin") != VALUE_VERSION]}
        if validate_partitions(base) != manifest["baseline_data_audit"]:
            raise ValueError("Original train/development/assessment records changed")
        added = [r for r in data["train"] if r.get("training_origin") == VALUE_VERSION]
        if records_hash(added) != manifest["augmentation_audit"]["records_sha256"]:
            raise ValueError("Short training exercises changed")
        if not manifest.get("value_focus", {}).get("enabled"):
            raise ValueError("Value-focused bundle must enable its objective")
    if file_hash(root / "checkpoint/source.pt") != manifest["source_checkpoint_sha256"]:
        raise ValueError("Wrong standard curriculum checkpoint")
    if records_hash(read_jsonl(root / "curriculum/exposed-regression.jsonl")) != PROTECTED_DEVELOPMENT_SHA256:
        raise ValueError("Old reading regressions changed")
    return manifest, data


def run(root, output, device_name):
    import torch
    from biodiversity_ai.llm.instruction_training import atomic_save, batch_tensors, evaluate_loss, load_model
    manifest, data = verify_bundle(root)
    if output.exists() or output.with_suffix(".zip").exists() or output.is_relative_to(root):
        raise ValueError("Use a new output directory outside the preserved baseline")
    budget = manifest["budget"]
    focus = manifest.get("value_focus", {"enabled": False})
    if (budget["max_steps"] < budget["minimum_selection_step"] or budget["minimum_selection_step"] < 1
            or budget["evaluate_every"] < 1 or budget["batch_size"] < 6 or budget["max_new_tokens"] < 1):
        raise ValueError("Invalid bounded revision budget")
    if (not all(math.isfinite(budget[k]) for k in ("learning_rate", "contrastive_weight", "contrastive_margin"))
            or budget["learning_rate"] <= 0 or budget["contrastive_weight"] < 0 or budget["contrastive_margin"] < 0):
        raise ValueError("Invalid revision loss configuration")
    if focus["enabled"] and (not all(math.isfinite(focus[k]) and focus[k] >= 1 for k in ("value_weight", "citation_weight"))
                             or type(focus["warmup_steps"]) is not int or focus["warmup_steps"] < 1):
        raise ValueError("Invalid value-focused objective configuration")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU before running the cell")
    torch.manual_seed(manifest["seed"])
    model, tokenizer, parent = load_model(root / "checkpoint/source.pt", root / "transformer.json", root / "tokenizer.json", device)
    parent_manifest = parent["manifest"]
    del parent
    train = ([encode_focused(r, tokenizer, model.config.context_length, focus["value_weight"], focus["citation_weight"])
              for r in data["train"]] if focus["enabled"]
             else encode_loss_rows(data["train"], tokenizer, model.config.context_length))
    pairs = index_train_pairs(train)
    probe = development_probe(data["validation"])
    probe_loss_rows = encode_loss_rows(probe, tokenizer, model.config.context_length)
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Missing <pad>")
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    write_rows(output / "selection-probe.jsonl", probe)
    baseline = predict(model, tokenizer, probe, budget["max_new_tokens"])
    write_rows(output / "baseline-development-probe-predictions.jsonl", baseline)
    base_loss = evaluate_loss(model, probe_loss_rows, budget["batch_size"], pad, device)
    best_rank, best_step, history = rank_revision(baseline, base_loss), 0, []
    optimizer = torch.optim.AdamW(model.parameters(), lr=budget["learning_rate"], weight_decay=0.01)
    checkpoint_manifest = {"model_id": "stac-bot-curriculum-revision-candidate", "stage": "instruction_fine_tuning",
                           "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"],
                           "config_sha256": file_hash(root / "transformer.json"), "tokenizer_sha256": file_hash(root / "tokenizer.json"),
                           "prompt_version": parent_manifest.get("prompt_version"),
                           "revision": "value_focus_v1" if focus["enabled"] else "bounded_revision_v1",
                           "value_focus": focus,
                           "selection_uses": ("answerable_and_pair_gain_with_refusal_nonregression"
                                              if focus["enabled"] else "answerable_gain_with_refusal_nonregression_after_conversation_exposure"),
                           "release_ready": False}
    def save(name, step):
        atomic_save({"model": model.state_dict(), "optimizer": optimizer.state_dict(), "step": step,
                     "manifest": checkpoint_manifest, "rng_state": torch.get_rng_state(),
                     "cuda_rng_state": torch.cuda.get_rng_state_all() if device.type == "cuda" else []}, output / name)
    save("best.pt", 0)
    exposure = Counter()
    for step in range(1, budget["max_steps"] + 1):
        chosen = (value_balanced_batch(train, pairs, step, manifest["seed"], budget["batch_size"], focus["warmup_steps"])
                  if focus["enabled"] else balanced_batch(train, pairs, step, manifest["seed"], budget["batch_size"]))
        exposure.update(r["kind"] for r in chosen)
        positions, negatives = (weighted_wrong_targets(chosen, pairs, tokenizer, model.config.context_length, focus)
                                if focus["enabled"] else wrong_targets(chosen, pairs, tokenizer, model.config.context_length))
        model.train()
        x, y = batch_tensors(chosen, pad, device)
        optimizer.zero_grad(set_to_none=True)
        logits, sft_loss = model(x, y)
        unweighted_loss = sft_loss
        weights = batch_weights(chosen, y) if focus["enabled"] else None
        if focus["enabled"]:
            sft_loss = focused_loss(logits, y, weights)
        contrast = sft_loss * 0
        if negatives:
            negative_x, negative_y = batch_tensors(negatives, pad, device)
            negative_logits, _ = model(negative_x)
            correct_nll = (focused_loss(logits, y, weights, per_example=True)[positions]
                           if focus["enabled"] else per_example_nll(logits, y)[positions])
            wrong_nll = (focused_loss(negative_logits, negative_y, batch_weights(negatives, negative_y), per_example=True)
                         if focus["enabled"] else per_example_nll(negative_logits, negative_y))
            contrast = margin_loss(correct_nll, wrong_nll, budget["contrastive_margin"])
        loss = sft_loss + budget["contrastive_weight"] * contrast
        if not torch.isfinite(loss):
            raise ValueError(f"Non-finite revision loss at step {step}")
        loss.backward()
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
        optimizer.step()
        if step % 25 == 0:
            print(json.dumps({"step": step, "sft_loss": float(sft_loss.detach()),
                              "unweighted_sft_loss": float(unweighted_loss.detach()),
                              "contrastive_loss": float(contrast.detach()), "value_focus": focus["enabled"]}), flush=True)
        if step % budget["evaluate_every"] == 0 or step == budget["max_steps"]:
            predictions = predict(model, tokenizer, probe, budget["max_new_tokens"])
            val_loss = evaluate_loss(model, probe_loss_rows, budget["batch_size"], pad, device)
            eligible = eligible_revision(predictions, baseline, step, budget["minimum_selection_step"], exposure)
            if focus["enabled"]:
                eligible = eligible and has_pair_gain(predictions, baseline)
            rank = rank_revision(predictions, val_loss)
            if eligible and rank > best_rank:
                best_rank, best_step = rank, step
                save("best.pt", step)
            save("latest.pt", step)
            write_rows(output / f"development-probe-step-{step}.jsonl", predictions)
            history.append({"step": step, "content": content_metrics(predictions), "probe": summarize(predictions),
                            "eligible": eligible, "validation_loss": val_loss, "gradient_norm": float(norm), "best_step": best_step})
            write_json(output / "training-metrics.json", history)
            print(json.dumps(history[-1], ensure_ascii=False), flush=True)
    del optimizer
    selected = torch.load(output / "best.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(selected["model"])
    del selected
    reports, contents = {}, {}
    for part in ("validation", "assessment"):
        results = predict(model, tokenizer, data[part], budget["max_new_tokens"])
        write_rows(output / f"{part}-candidate-predictions.jsonl", results)
        reports[part], contents[part] = summarize(results), content_metrics(results)
    old_cases = predict(model, tokenizer, reading_cases(), budget["max_new_tokens"], regression=True)
    write_rows(output / "exposed-regression-candidate-predictions.jsonl", old_cases)
    parent_summary = json.loads((root / "baseline-summary.json").read_text(encoding="utf-8"))
    summary = {"status": "bounded_revision_complete_awaiting_review", "best_step": best_step,
               "variant": "value_focus_v1" if focus["enabled"] else "paired_revision_v1", "value_focus": focus,
               "baseline_selected": best_step == 0, "revision_accepted_on_development": best_step > 0,
               "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"], "candidate_sha256": file_hash(output / "best.pt"),
               "baseline_probe": content_metrics(baseline), "final": reports, "content_results": contents,
               "previous_standard_results": parent_summary["final"], "exposed_regression": summarize_reading(old_cases),
               "training_exposure": dict(exposure), "assessment_used_for_selection": False,
               "assessment_was_previously_exposed": True, "release_ready": False,
               "original_checkpoint_preserved": file_hash(root / "checkpoint/source.pt") == manifest["source_checkpoint_sha256"],
               "app_integration": {"real_sources": "not_tested", "images": "not_tested", "persistent_chat_memory": "not_tested"},
               "limitations": ["One bounded revision; no automatic retries or further training rounds.",
                               "Development gain does not guarantee assessment or real-world improvement.",
                               "Assessment has been used in the previous curriculum review; it is not a new final test.",
                               "Raw model answers are scored; guard substitutions are not model successes."]}
    write_json(output / "curriculum-revision-summary.json", summary)
    for name in ("transformer.json", "tokenizer.json", "baseline-summary.json"):
        shutil.copyfile(root / name, output / name)
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()})
    with ZipFile(output.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"Download: {output.with_suffix('.zip')}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    root = args.bundle.resolve()
    manifest, _ = verify_bundle(root)
    if not args.execute:
        print(json.dumps({"status": "plan_only", "budget": manifest["budget"], "data_audit": manifest["data_audit"]}, indent=2))
        return
    run(root, args.output.resolve(), args.device)


if __name__ == "__main__":
    main()
