"""Bounded evidence-reading SFT, selected on development; never auto-publishes a model."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import random
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.evidence_curriculum_data import score_answer, summarize, validate_partitions
from biodiversity_ai.llm.evidence_reading import reading_cases, score_reading_answer, summarize_reading
from biodiversity_ai.llm.instruction_data import encode_example, read_jsonl
from biodiversity_ai.llm.small_learning_data import PROTECTED_DEVELOPMENT_SHA256
from biodiversity_ai.llm.training_data import file_hash, records_hash


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def verify_bundle(root):
    manifest = json.loads((root / "evidence-curriculum-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("run_type") != "evidence_curriculum_sft_v1":
        raise ValueError("Wrong dataset bundle")
    for name, expected in manifest["files_sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path) != expected:
            raise ValueError(f"Bundle changed: {name}")
    data = {part: list(read_jsonl(root / f"curriculum/{part}.jsonl"))
            for part in ("train", "validation", "assessment")}
    if validate_partitions(data) != manifest["data_audit"]:
        raise ValueError("Partition audit changed")
    if file_hash(root / "checkpoint/source.pt") != manifest["source_checkpoint_sha256"]:
        raise ValueError("Wrong initial research checkpoint")
    if records_hash(read_jsonl(root / "curriculum/exposed-regression.jsonl")) != PROTECTED_DEVELOPMENT_SHA256:
        raise ValueError("The old 17 regression cases must remain unchanged")
    return manifest, data


def development_probe(rows):
    """Two complete groups preserve pairs and all task families for selection."""
    groups = sorted({r["group_id"] for r in rows})
    if len(groups) < 2:
        raise ValueError("At least two development groups required")
    chosen = {groups[0], groups[-1]}
    return [r for r in rows if r["group_id"] in chosen]


def training_pool(rows, step, max_steps):
    """Progress from short source copying to distractors, then full conversations."""
    progress = step / max_steps
    if progress <= 0.2:
        allowed = {"direct", "no_evidence"}
        phase = "short_reading"
    elif progress <= 0.5:
        allowed = {"direct", "distractor", "no_evidence", "wrong_entity", "wrong_section"}
        phase = "source_and_citation"
    else:
        allowed = {r["kind"] for r in rows}
        phase = "conversation_and_updates"
    pool = [r for r in rows if r["kind"] in allowed]
    if not pool or any(r["partition"] != "train" or r["training_permitted"] is not True for r in pool):
        raise ValueError("Only permitted training records may enter the optimizer")
    return phase, pool


def rank_candidate(predictions, loss):
    if not math.isfinite(loss):
        raise ValueError("Non-finite development loss")
    result = summarize(predictions)
    return result["passed"], result["pairs_passed"], -loss


def encode_loss_rows(rows, tokenizer, context):
    result = []
    for row in rows:
        encoded = encode_example(row, tokenizer, context)
        if encoded is None:
            raise ValueError(f"Oversized curriculum row: {row['example_id']}")
        result.append({**row, **encoded})
    return result


def predict(model, tokenizer, rows, max_new_tokens, regression=False):
    from biodiversity_ai.llm.instruction_training import generate
    model.eval()
    results = []
    for index, row in enumerate(rows, 1):
        prediction = generate(model, tokenizer, row, max_new_tokens, 0, 1.0)
        score = score_reading_answer(row, prediction["answer"]) if regression else score_answer(row, prediction["answer"])
        results.append({**row, **prediction, "score": score})
        if index % 48 == 0:
            print(f"Generation: {index}/{len(rows)}", flush=True)
    return results


def run(root, output, device_name):
    import torch
    from biodiversity_ai.llm.instruction_training import atomic_save, batch_tensors, evaluate_loss, load_model
    manifest, data = verify_bundle(root)
    if output.exists() or output.with_suffix(".zip").exists() or output.is_relative_to(root):
        raise ValueError("Use a new output directory outside the immutable bundle")
    budget = manifest["budget"]
    for name in ("max_steps", "evaluate_every", "batch_size", "max_new_tokens"):
        if type(budget[name]) is not int or budget[name] < 1:
            raise ValueError(f"Invalid budget: {name}")
    if not math.isfinite(budget["learning_rate"]) or budget["learning_rate"] <= 0:
        raise ValueError("Invalid learning rate")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU before running this cell")
    torch.manual_seed(manifest["seed"])
    model, tokenizer, parent = load_model(root / "checkpoint/source.pt", root / "transformer.json", root / "tokenizer.json", device)
    parent_manifest = parent["manifest"]
    del parent
    train = encode_loss_rows(data["train"], tokenizer, model.config.context_length)
    probe = development_probe(data["validation"])
    probe_loss_rows = encode_loss_rows(probe, tokenizer, model.config.context_length)
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Tokenizer lacks <pad>")
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    write_rows(output / "selection-probe.jsonl", probe)
    optimizer = torch.optim.AdamW(model.parameters(), lr=budget["learning_rate"], weight_decay=0.01)
    baseline = predict(model, tokenizer, probe, budget["max_new_tokens"])
    write_rows(output / "baseline-development-probe-predictions.jsonl", baseline)
    baseline_loss = evaluate_loss(model, probe_loss_rows, budget["batch_size"], pad, device)
    best_rank = rank_candidate(baseline, baseline_loss)
    best_step, history = 0, []
    checkpoint_manifest = {"model_id": "stac-bot-evidence-curriculum-candidate", "stage": "instruction_fine_tuning",
                           "curriculum_version": manifest["data_audit"]["version"],
                           "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"],
                           "config_sha256": file_hash(root / "transformer.json"),
                           "tokenizer_sha256": file_hash(root / "tokenizer.json"),
                           "prompt_version": parent_manifest.get("prompt_version"),
                           "selection_uses": "development_probe_task_pass_pairs_then_loss",
                           "data_audit": manifest["data_audit"], "release_ready": False}
    def save(name, step):
        atomic_save({"model": model.state_dict(), "optimizer": optimizer.state_dict(), "step": step,  # noqa: F821
                     "manifest": checkpoint_manifest, "rng_state": torch.get_rng_state(),
                     "cuda_rng_state": torch.cuda.get_rng_state_all() if device.type == "cuda" else []}, output / name)
    save("best.pt", 0)
    exposure = Counter()
    warmup = max(1, min(50, budget["max_steps"] // 10))
    for step in range(1, budget["max_steps"] + 1):
        phase, pool = training_pool(train, step, budget["max_steps"])
        chosen = random.Random(manifest["seed"] + step).sample(pool, min(budget["batch_size"], len(pool)))
        exposure.update(r["kind"] for r in chosen)
        model.train()  # Restore normal dropout for SFT, unlike the memorization diagnostic.
        x, y = batch_tensors(chosen, pad, device)
        progress = max(0, step - warmup) / max(1, budget["max_steps"] - warmup)
        lr = budget["learning_rate"] * (step / warmup if step <= warmup else 0.1 + 0.9 * (1 + math.cos(math.pi * progress)) / 2)
        for group in optimizer.param_groups:
            group["lr"] = lr
        optimizer.zero_grad(set_to_none=True)
        _, loss = model(x, y)
        if not torch.isfinite(loss):
            raise ValueError(f"Non-finite loss at step {step}")
        loss.backward()
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
        optimizer.step()
        if step % 25 == 0:
            print(json.dumps({"step": step, "phase": phase, "loss": float(loss.detach()), "lr": lr}), flush=True)
        if step % budget["evaluate_every"] == 0 or step == budget["max_steps"]:
            predictions = predict(model, tokenizer, probe, budget["max_new_tokens"])
            val_loss = evaluate_loss(model, probe_loss_rows, budget["batch_size"], pad, device)
            rank = rank_candidate(predictions, val_loss)
            if rank > best_rank:
                best_rank, best_step = rank, step
                save("best.pt", step)
            save("latest.pt", step)
            write_rows(output / f"development-probe-step-{step}.jsonl", predictions)
            history.append({"step": step, "phase": phase, "validation_loss": val_loss,
                            "probe": summarize(predictions), "gradient_norm": float(norm), "best_step": best_step})
            write_json(output / "training-metrics.json", history)
            print(json.dumps(history[-1], ensure_ascii=False), flush=True)
    del optimizer
    selected = torch.load(output / "best.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(selected["model"])
    del selected
    # Only now evaluate the chosen model on assessment and the exposed 17 regressions.
    final_reports = {}
    for name in ("validation", "assessment"):
        results = predict(model, tokenizer, data[name], budget["max_new_tokens"])
        write_rows(output / f"{name}-candidate-predictions.jsonl", results)
        final_reports[name] = summarize(results)
    old_regression = predict(model, tokenizer, reading_cases(), budget["max_new_tokens"], regression=True)
    write_rows(output / "exposed-regression-candidate-predictions.jsonl", old_regression)
    summary = {"status": "awaiting_review", "best_step": best_step, "baseline_selected": best_step == 0,
               "parent_checkpoint_sha256": manifest["source_checkpoint_sha256"],
               "candidate_sha256": file_hash(output / "best.pt"),
               "baseline_selection_probe": summarize(baseline), "final": final_reports,
               "exposed_regression": summarize_reading(old_regression), "training_exposure": dict(exposure),
               "assessment_used_for_selection": False, "guarded_answers_counted_as_model_success": False,
               "original_checkpoint_preserved": file_hash(root / "checkpoint/source.pt") == manifest["source_checkpoint_sha256"],
               "app_integration": {"real_sources": "not_tested", "images": "not_tested", "persistent_chat_memory": "not_tested"},
               "synthetic_diagnostic_only": True, "release_ready": False,
               "limitations": ["Supplied chat history is not a test of backend session persistence.",
                               "Synthetic source URNs are not real source URLs or image provenance.",
                               "Controlled task scores are not real-world factual accuracy.",
                               "The old 17 regression probes were already exposed."]}
    write_json(output / "curriculum-summary.json", summary)
    for name in ("transformer.json", "tokenizer.json"):
        shutil.copyfile(root / name, output / name)
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p)
                                          for p in output.rglob("*") if p.is_file()})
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
