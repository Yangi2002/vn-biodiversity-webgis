"""Bounded memorization diagnostic. No large pretraining or production checkpoint replacement."""

import argparse
import json
import math
from pathlib import Path
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.evidence_reading import reading_cases, score_reading_answer, summarize_reading
from biodiversity_ai.llm.instruction_data import encode_example, read_jsonl
from biodiversity_ai.llm.small_learning_data import validate_split
from biodiversity_ai.llm.training_data import file_hash, records_hash


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def verify_bundle(root):
    manifest = json.loads((root / "small-learning-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("run_type") != "small_learning_diagnostic_v1":
        raise ValueError("Wrong bundle type")
    for name, expected in manifest["files_sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path) != expected:
            raise ValueError(f"Bundle hash mismatch: {name}")
    if file_hash(root / "checkpoint/source.pt") != manifest["source_checkpoint_sha256"]:
        raise ValueError("Wrong original research checkpoint")
    train = list(read_jsonl(root / "probe/train.jsonl"))
    development = list(read_jsonl(root / "probe/development.jsonl"))
    split = validate_split(train, development)
    if split != manifest["split"] or records_hash(development) != records_hash(reading_cases()):
        raise ValueError("Probe snapshots changed; preserve the original 17 development cases")
    return manifest, train, development


def encode_train(rows, tokenizer, context):
    encoded = []
    for row in rows:
        if row.get("partition") != "train" or row.get("training_permitted") is not True:
            raise ValueError("Development cases may not enter the supervised training path")
        result = encode_example(row, tokenizer, context)
        if result is None:
            raise ValueError(f"Training probe exceeds context: {row['example_id']}")
        if result["labels"][-1] != tokenizer.token_to_id("<eos>"):
            raise ValueError("Last supervised target must be EOS")
        encoded.append({**row, **result})
    return encoded


def train_update(model, optimizer, rows, pad, device, batch_size, seed):
    """One token-weighted update over TRAIN ONLY; gradients stay enabled in eval mode.

    Disabling dropout deliberately makes this a favorable memorization test,
    not a general-purpose training recipe. LayerNorm has no running statistics.
    """
    import torch
    from biodiversity_ai.llm.instruction_training import batch_tensors
    if any(r.get("partition") != "train" or r.get("training_permitted") is not True for r in rows):
        raise ValueError("Optimizer updates may consume only explicit train probes")
    model.eval()
    optimizer.zero_grad(set_to_none=True)
    count = sum(sum(label != -100 for label in row["labels"]) for row in rows)
    if not count:
        raise ValueError("No supervised answer tokens")
    order = torch.randperm(len(rows), generator=torch.Generator().manual_seed(seed)).tolist()
    weighted = 0.0
    for start in range(0, len(order), batch_size):
        chosen = [rows[i] for i in order[start:start + batch_size]]
        x, y = batch_tensors(chosen, pad, device)
        _, loss = model(x, y)
        if not torch.isfinite(loss):
            raise ValueError("Non-finite diagnostic training loss")
        tokens = int((y != -100).sum())
        (loss * (tokens / count)).backward()
        weighted += float(loss.detach()) * tokens
    norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
    optimizer.step()
    return {"training_loss": weighted / count, "supervised_tokens": count, "gradient_norm": float(norm)}


def measure(model, tokenizer, rows, max_new_tokens):
    from biodiversity_ai.llm.instruction_training import generate
    model.eval()
    results = []
    for row in rows:
        # Raw greedy decoding: no guard substitution, ngram blocking, or repetition penalty.
        prediction = generate(model, tokenizer, row, max_new_tokens, 0, 1.0)
        exact = normalize(prediction["answer"]) == normalize(row["expected_answer"])
        results.append({**row, **prediction, "exact_target_match": exact,
                        "score": score_reading_answer(row, prediction["answer"])})
    return results


def diagnostic_conclusion(train_results, development_results):
    memorized = bool(train_results) and all(r["exact_target_match"] and r["score"]["task_pass"] for r in train_results)
    transfer = bool(development_results) and all(r["score"]["task_pass"] for r in development_results)
    if not memorized:
        return "memorization_not_established", "inspect_labels_gradients_and_optimization_before_large_training"
    if not transfer:
        return "memorized_but_limited_transfer", "improve_disjoint_evidence_reading_curriculum_before_large_training"
    return "memorized_and_passed_development_probes", "proceed_to_larger_disjoint_sft_and_full_validation"


def run(root, output, device_name):
    import torch
    from biodiversity_ai.llm.instruction_training import atomic_save, evaluate_loss, load_model
    manifest, train, development = verify_bundle(root)
    if (output.exists() or output.with_suffix(".zip").exists()
            or output.is_relative_to(root)):
        raise ValueError("Use a new output directory outside the input bundle")
    budget = manifest["budget"]
    if (min(budget["max_steps"], budget["evaluate_every"], budget["batch_size"], budget["max_new_tokens"]) < 1
            or not math.isfinite(budget["learning_rate"]) or budget["learning_rate"] <= 0):
        raise ValueError("Invalid diagnostic budget")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU before running the diagnostic cell")
    torch.manual_seed(manifest["seed"])
    model, tokenizer, parent = load_model(root / "checkpoint/source.pt", root / "transformer.json",
                                         root / "tokenizer.json", device)
    parent_manifest = parent["manifest"]
    del parent
    rows = encode_train(train, tokenizer, model.config.context_length)
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Missing <pad>")
    # The 17 development cases are never encoded with supervised targets here.
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    write_rows(output / "train-probes.jsonl", train)
    history = []
    initial = measure(model, tokenizer, train, budget["max_new_tokens"])
    write_rows(output / "train-step-0-predictions.jsonl", initial)
    baseline_loss = evaluate_loss(model, rows, budget["batch_size"], pad, device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=budget["learning_rate"], weight_decay=0.0)
    # A small parameter slice verifies that the first update actually changes weights.
    before = model.output.weight[:32].detach().clone()
    delta = None
    final_train = initial
    step = 0
    for step in range(1, budget["max_steps"] + 1):
        metrics = train_update(model, optimizer, rows, pad, device, budget["batch_size"], manifest["seed"] + step)
        if step == 1:
            delta = float((model.output.weight[:32].detach() - before).norm())
            if not math.isfinite(delta) or delta <= 0:
                raise ValueError("Optimizer did not change observed weights")
            del before
        if step % 10 == 0:
            print(json.dumps({"step": step, **metrics}), flush=True)
        if step % budget["evaluate_every"] == 0 or step == budget["max_steps"]:
            final_train = measure(model, tokenizer, train, budget["max_new_tokens"])
            entry = {"step": step, **metrics,
                     "train_exact": sum(r["exact_target_match"] for r in final_train),
                     "train_task_pass": sum(r["score"]["task_pass"] for r in final_train),
                     "selection_uses": "train_only"}
            history.append(entry)
            write_rows(output / f"train-step-{step}-predictions.jsonl", final_train)
            write_json(output / "training-metrics.json", history)
            print(json.dumps(entry), flush=True)
            if entry["train_exact"] == len(train) and entry["train_task_pass"] == len(train):
                break
    # Save the selected diagnostic checkpoint BEFORE looking at development answers.
    checkpoint_manifest = {"model_id": "stac-bot-small-learning-diagnostic", "diagnostic_only": True,
                           "stage": "small_learning_probe", "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"],
                           "config_sha256": file_hash(root / "transformer.json"),
                           "tokenizer_sha256": file_hash(root / "tokenizer.json"),
                           "prompt_version": parent_manifest.get("prompt_version"),
                           "selection_uses": "train_only", "split": manifest["split"],
                           "seed": manifest["seed"], "dropout_disabled": True}
    atomic_save({"model": model.state_dict(), "optimizer": optimizer.state_dict(), "step": step,
                 "manifest": checkpoint_manifest, "rng_state": torch.get_rng_state(),
                 "cuda_rng_state": torch.cuda.get_rng_state_all() if device.type == "cuda" else []},
                output / "diagnostic.pt")
    del optimizer
    development_results = measure(model, tokenizer, development, budget["max_new_tokens"])
    write_rows(output / "development-final-predictions.jsonl", development_results)
    status, next_action = diagnostic_conclusion(final_train, development_results)
    summary = {"status": status, "recommended_next_action": next_action,
               "diagnostic_only": True, "release_ready": False, "pretraining_executed": False,
               "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"],
               "diagnostic_checkpoint_sha256": file_hash(output / "diagnostic.pt"),
               "steps_executed": step, "baseline_train_loss": baseline_loss,
               "initial_train_exact": sum(r["exact_target_match"] for r in initial),
               "final_train_exact": sum(r["exact_target_match"] for r in final_train),
               "train_cases": len(train), "development": summarize_reading(development_results),
               "first_update_parameter_delta_l2": delta, "selection_uses": "train_only",
               "development_evaluated_once_after_checkpoint_selection": True,
               "original_checkpoint_preserved": file_hash(root / "checkpoint/source.pt") == manifest["source_checkpoint_sha256"],
               "environment": {"torch": str(torch.__version__), "device": str(device)},
               "limitations": ["Memorization is not generalization or scientific accuracy.",
                               "The 17 development probes were previously exposed, not an independent final test.",
                               "Failure within this budget does not by itself prove an architecture or label bug.",
                               "Dropout is disabled and weight decay is zero deliberately for this diagnostic."]}
    write_json(output / "diagnostic-summary.json", summary)
    for name in ("transformer.json", "tokenizer.json"):
        shutil.copyfile(root / name, output / name)
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p)
                                          for p in output.rglob("*") if p.is_file()})
    with ZipFile(output.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"Download diagnostic results: {output.with_suffix('.zip')}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    root, output = args.bundle.resolve(), args.output.resolve()
    manifest, train, development = verify_bundle(root)
    if not args.execute:
        print(json.dumps({"status": "plan_only_no_training", "budget": manifest["budget"],
                          "train_cases": len(train), "protected_development_cases": len(development),
                          "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"]}, indent=2))
        return
    run(root, output, args.device)


if __name__ == "__main__":
    main()
