"""One bounded native Transformer repair, with real-source supervision and explicit gates."""

import argparse
import gc
import json
import math
from pathlib import Path
import random
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.ai05_evaluation import write_json, write_rows
from biodiversity_ai.llm.grounded_sources import snapshot_hash, source_response
from biodiversity_ai.llm.instruction_data import PROMPT_VERSION, read_jsonl, render_prompt
from biodiversity_ai.llm.source_assessment import assess
from biodiversity_ai.llm.source_context import encode_source_example, input_view
from biodiversity_ai.llm.source_protocol import select_probe, validate_training_gate, verify_freeze
from biodiversity_ai.llm.evidence_policy import banned_ngram_tokens, repetition_detected
from biodiversity_ai.llm.source_repair_data import VERSION, entity_set, metrics, validation_coverage
from biodiversity_ai.llm.training_data import file_hash, records_hash


def verify_bundle(root):
    manifest = json.loads((root / "source-repair-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("run_type") != "real_source_repair_v1" or manifest["source"]["archive_member"] != "latest.pt":
        raise ValueError("Use the native latest.pt real-source repair bundle")
    if manifest.get("repair_policy_version") != VERSION:
        raise ValueError("Rebuild the bundle with real-source-repair-v3 and its diagnostic/evaluation protocol")
    required = {"checkpoint/source.pt", "transformer.json", "tokenizer.json",
                "data/train.jsonl", "data/development.jsonl", "data/confirmation.jsonl",
                "data/original-validation.jsonl", "data/review-queue.jsonl",
                "data/diagnostic-probe.jsonl", "evaluation-freeze.json"}
    if not required <= manifest["files_sha256"].keys():
        raise ValueError("Incomplete real-source bundle")
    for name, expected in manifest["files_sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file() or file_hash(path) != expected:
            raise ValueError(f"Changed bundle file: {name}")
    if file_hash(root / "checkpoint/source.pt") != manifest["source"]["sha256"]:
        raise ValueError("Wrong starting checkpoint")
    data = {name: list(read_jsonl(root / f"data/{name}.jsonl"))
            for name in ("train", "development", "confirmation")}
    for name, rows in data.items():
        if not rows or records_hash(rows) != manifest["data_audit"][name]["records_sha256"]:
            raise ValueError(f"Changed data snapshot: {name}")
        if any(r["training_permitted"] != (name == "train") for r in rows):
            raise ValueError("Held-out data cannot be trained")
    for a, b in (("train", "development"), ("train", "confirmation"), ("development", "confirmation")):
        if entity_set(data[a]) & entity_set(data[b]):
            raise ValueError(f"Entity leakage: {a}/{b}")
        a_docs = {e["document_id"] for r in data[a] for e in r["evidence"]}
        b_docs = {e["document_id"] for r in data[b] for e in r["evidence"]}
        if a_docs & b_docs:
            raise ValueError(f"Source document leakage: {a}/{b}")
    coverage = validation_coverage(list(read_jsonl(root / "data/original-validation.jsonl")),
        [*data["development"], *data["confirmation"]], list(read_jsonl(root / "data/review-queue.jsonl")))
    if (coverage != manifest.get("validation_coverage") or coverage["missing_parent_ids"]
            or coverage["unaccounted_original_refusal_ids"]):
        raise ValueError("Validation coverage mismatch or missing original refusals")
    verify_freeze(root, manifest, data)
    if records_hash(list(read_jsonl(root / "data/diagnostic-probe.jsonl"))) != manifest["diagnostic_probe_sha256"]:
        raise ValueError("Diagnostic probe changed")
    return manifest, data


def epoch_order(rows, seed):
    """Visit all positives; sample negatives at a 3:1 positive/negative ratio."""
    rng = random.Random(seed)
    positives = [i for i, r in enumerate(rows) if not r["expected_refusal"]]
    negatives = [i for i, r in enumerate(rows) if r["expected_refusal"]]
    if not positives or not negatives:
        raise ValueError("Real-source training requires positives and explicit negatives")
    buckets = {}
    for index in negatives:
        buckets.setdefault(rows[index]["kind"], []).append(index)
    kinds = sorted(buckets)
    rng.shuffle(kinds)
    selected_negatives = [rng.choice(buckets[kinds[i % len(kinds)]])
                          for i in range(max(len(kinds), len(positives) // 3))]
    order = positives + selected_negatives
    rng.shuffle(order)
    return order


def validate_cache(model, tokenizer, row):
    import torch
    ids = tokenizer.encode(render_prompt(input_view(row)), add_special_tokens=False).ids[:32]
    x = torch.tensor([ids], device=next(model.parameters()).device)
    with torch.inference_mode():
        ordinary, _ = model(x)
        cached, cache = model.forward_cached(x)
        if not torch.allclose(ordinary, cached, rtol=1e-4, atol=1e-4):
            raise ValueError("KV prefill disagrees with ordinary forward; stop before training")
        next_token = ordinary[:, -1].argmax(-1, keepdim=True)
        ordinary_step, _ = model(torch.cat((x, next_token), dim=1))
        cached_step, _ = model.forward_cached(next_token, cache)
        if not torch.allclose(ordinary_step[:, -1:], cached_step, rtol=1e-4, atol=1e-4):
            raise ValueError("KV decoding disagrees with ordinary forward; stop before training")
    return {"prefill_checked": True, "one_token_decode_checked": True, "rtol": 1e-4, "atol": 1e-4}


def generate_raw(model, tokenizer, row, budget, cached=True, no_repeat_ngram_size=0, repetition_penalty=1.0):
    import torch
    if budget < 1 or no_repeat_ngram_size < 0 or repetition_penalty < 1 or not math.isfinite(repetition_penalty):
        raise ValueError("Invalid decoding budget/controls")
    prefix = tokenizer.encode(render_prompt(input_view(row)), add_special_tokens=False).ids
    room = model.config.context_length - len(prefix)
    if room <= 0:
        return {"answer": "", "finish_reason": "prompt_exceeds_context", "generated_tokens": 0}
    eos = tokenizer.token_to_id("<eos>")
    if eos is None:
        raise ValueError("Missing EOS")
    generated, cache, reason = [], None, "token_limit"
    device = next(model.parameters()).device
    with torch.inference_mode():
        for index in range(min(budget, room)):
            ids = prefix if index == 0 else [generated[-1]]
            x = torch.tensor([ids if cached else prefix + generated], device=device)
            if cached:
                logits, cache = model.forward_cached(x, cache)
            else:
                logits, _ = model(x)
            if not torch.isfinite(logits[:, -1]).all():
                raise ValueError("Non-finite generation logits")
            scores = logits[0, -1].clone()
            for token_id in set(generated):
                scores[token_id] = scores[token_id] * repetition_penalty if scores[token_id] < 0 else scores[token_id] / repetition_penalty
            if no_repeat_ngram_size:
                for token_id in banned_ngram_tokens(generated, no_repeat_ngram_size) - {eos}:
                    scores[token_id] = -float("inf")
                for name in ("<pad>", "<unk>", "<bos>", "<system>", "<user>", "<assistant>"):
                    token_id = tokenizer.token_to_id(name)
                    if token_id is not None and token_id != eos:
                        scores[token_id] = -float("inf")
            if not torch.isfinite(scores).any():
                reason = "no_valid_token"
                break
            token = int(scores.argmax())
            generated.append(token)
            if token == eos:
                reason = "eos"
                break
            if no_repeat_ngram_size and repetition_detected(tokenizer.decode(generated, skip_special_tokens=True)):
                reason = "repetition_stopped"
                break
        if reason != "eos" and len(generated) == room:
            reason = "context_limit"
    return {"answer": tokenizer.decode(generated, skip_special_tokens=True).strip(),
            "finish_reason": reason, "prompt_tokens": len(prefix), "generated_tokens": len(generated),
            "repetition_detected": repetition_detected(tokenizer.decode(generated, skip_special_tokens=True))}


def predict(model, tokenizer, rows, output, budget, cached, checkpoint_sha256, compare_decoding=False):
    predictions, controlled_predictions = [], []
    with output.open("x", encoding="utf-8") as stream:
        for index, row in enumerate(rows, 1):
            result = generate_raw(model, tokenizer, row, budget, cached)
            score = assess(row, result["answer"], result["finish_reason"])
            if result["finish_reason"] == "prompt_exceeds_context":
                score["task_pass"] = False
            view = input_view(row)
            prediction = {**row, **result, "score": score, "checkpoint_sha256": checkpoint_sha256,
                          "presentation": source_response(result["answer"], view["evidence"], view["question"], view.get("history", [])),
                          "review": {field: None for field in ("correct_entity", "correct_intent", "factual_correct",
                              "grounded", "citation_supported", "complete", "appropriate_abstention",
                              "hallucinated", "repeated")}}
            if compare_decoding:
                controlled = generate_raw(model, tokenizer, row, budget, cached, 4, 1.1)
                controlled_score = assess(row, controlled["answer"], controlled["finish_reason"])
                prediction["controlled_generation"] = {**controlled, "score": controlled_score,
                    "presentation": source_response(controlled["answer"], view["evidence"], view["question"], view.get("history", []))}
                controlled_predictions.append({**row, **controlled, "score": controlled_score})
            predictions.append(prediction)
            stream.write(json.dumps(prediction, ensure_ascii=False) + "\n")
            stream.flush()
            if index % 50 == 0 or index == len(rows):
                print(f"{output.stem}: {index}/{len(rows)}", flush=True)
    report = metrics(predictions)
    if compare_decoding:
        report["controlled_metrics"] = metrics(controlled_predictions)
    return report


def rank(report):
    return (report["answerable"]["rate"] or 0, report["conversation"]["rate"] or 0,
            report["refusal"]["rate"] or 0)


def eligible_checkpoint(candidate, baseline, selected):
    """Require an actual reading gain, successful conversation and no regressions."""
    groups = ("answerable", "conversation", "refusal")
    for group in groups:
        counts = [report[group]["cases"] for report in (candidate, baseline, selected)]
        if any(count <= 0 for count in counts) or len(set(counts)) != 1:
            return False
    if (candidate["answerable"]["passed"] <= baseline["answerable"]["passed"]
            or candidate["conversation"]["passed"] <= 0):
        return False
    if any(candidate[group]["passed"] < reference[group]["passed"]
           for group in groups for reference in (baseline, selected)):
        return False
    return rank(candidate) > rank(selected)


def run(root, output, device_name, cached=True):
    import torch
    from biodiversity_ai.llm.instruction_training import atomic_save, batch_tensors, evaluate_loss, load_model

    manifest, data = verify_bundle(root)
    if manifest.get("mode") != "train":
        raise ValueError("This is a diagnostic-only bundle; run source_diagnostic, not training")
    if "diagnostic-gate.json" not in manifest["files_sha256"]:
        raise ValueError("Missing hash-bound diagnostic gate")
    validate_training_gate(json.loads((root / "diagnostic-gate.json").read_text(encoding="utf-8")), manifest)
    if output.exists() or output.with_suffix(".zip").exists() or output.resolve().is_relative_to(root.resolve()):
        raise ValueError("Use a fresh output directory outside the input bundle")
    budget = manifest["budget"]
    if not (1 <= budget["epochs"] <= 5 and budget["batch_size"] > 0 and budget["accumulate"] > 0
            and 0 < budget["learning_rate"] <= 0.0001 and budget["max_new_tokens"] > 0):
        raise ValueError("Invalid bounded repair budget")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU first")
    torch.manual_seed(manifest["seed"])
    model, tokenizer, source = load_model(root / "checkpoint/source.pt", root / "transformer.json", root / "tokenizer.json", device)
    if source["manifest"].get("prompt_version") not in (None, PROMPT_VERSION):
        raise ValueError("Prompt mismatch")
    if source["manifest"].get("revision") not in ("value_focus_v1", "real_source_repair_v1", "real-source-repair-v2", VERSION) or source.get("step", 0) < 1:
        raise ValueError("Expected the trained value-SFT or reviewed source-repair latest checkpoint")
    parent_step = source["step"]
    del source
    model.eval()
    cache_audit = validate_cache(model, tokenizer, data["train"][0]) if cached else {"enabled": False}
    encoded = {name: [encode_source_example(r, tokenizer, model.config.context_length) for r in rows]
               for name, rows in data.items()}
    if any(r is None for r in encoded["train"]):
        raise ValueError("Training data exceeds context; rebuild the reviewed bundle")
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Missing padding token")
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    shutil.copytree(root / "data", output / "data")
    if (root / "src").is_dir():
        shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    baseline = {}
    for name in ("development", "confirmation"):
        baseline[name] = predict(model, tokenizer, data[name], output / f"baseline-{name}-predictions.jsonl",
                                 budget["max_new_tokens"], cached, manifest["source"]["sha256"])
    # Confirmation metrics never enter the checkpoint selection below.
    selected_report, best_epoch, step, history = baseline["development"], 0, 0, []
    checkpoint_manifest = {"model_id": "stac-bot-real-source-repair", "stage": "instruction_fine_tuning",
        "revision": VERSION, "parent_checkpoint_sha256": manifest["source"]["sha256"],
        "parent_step": parent_step, "config_sha256": file_hash(root / "transformer.json"),
        "tokenizer_sha256": file_hash(root / "tokenizer.json"), "prompt_version": PROMPT_VERSION,
        "optimizer_reset": True, "source_repair_manifest_sha256": file_hash(root / "source-repair-manifest.json"),
        "test_used": False, "release_ready": False}

    def save(name, checkpoint_model):
        atomic_save({"model": checkpoint_model.state_dict(), "manifest": checkpoint_manifest,
                     "step": step, "rng_state": torch.get_rng_state()}, output / name)

    save("best.pt", model)
    optimizer = torch.optim.AdamW(model.parameters(), lr=budget["learning_rate"], weight_decay=0.01)
    effective = budget["batch_size"] * budget["accumulate"]
    order_size = len(epoch_order(data["train"], manifest["seed"]))
    total_steps = math.ceil(order_size / effective) * budget["epochs"]
    # BF16 where supported; FP32 on T4 avoids FP16 overflow in this small model.
    amp_enabled = device.type == "cuda" and torch.cuda.is_bf16_supported()
    stale_epochs, stopping_reason = 0, "epoch_budget_reached"
    for epoch in range(1, budget["epochs"] + 1):
        model.train()
        order = epoch_order(data["train"], manifest["seed"] + epoch)
        weighted_loss, supervised = 0.0, 0
        for start in range(0, len(order), effective):
            chosen = [encoded["train"][i] for i in order[start:start + effective]]
            count = sum(sum(v != -100 for v in r["labels"]) for r in chosen)
            optimizer.zero_grad(set_to_none=True)
            progress = step / max(1, total_steps - 1)
            warmup = min(1.0, (step + 1) / max(1, int(total_steps * 0.05)))
            lr = budget["learning_rate"] * warmup * (0.1 + 0.9 * (1 + math.cos(math.pi * progress)) / 2)
            for group in optimizer.param_groups:
                group["lr"] = lr
            for offset in range(0, len(chosen), budget["batch_size"]):
                x, y = batch_tensors(chosen[offset:offset + budget["batch_size"]], pad, device)
                tokens = int((y != -100).sum())
                with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=amp_enabled):
                    _, loss = model(x, y)
                if not torch.isfinite(loss):
                    raise ValueError("Non-finite SFT loss")
                (loss * tokens / count).backward()
                weighted_loss += float(loss.detach()) * tokens
                supervised += tokens
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
            optimizer.step()
            step += 1
            if step % 25 == 0:
                print(json.dumps({"epoch": epoch, "step": step, "train_answer_loss": weighted_loss / supervised,
                                  "lr": lr}), flush=True)
        model.eval()
        save("latest.pt", model)
        epoch_checkpoint_sha256 = file_hash(output / "latest.pt")
        development = predict(model, tokenizer, data["development"], output / f"epoch-{epoch}-development-predictions.jsonl",
                              budget["max_new_tokens"], cached, epoch_checkpoint_sha256)
        eligible = eligible_checkpoint(development, baseline["development"], selected_report)
        if eligible:
            best_epoch, selected_report = epoch, development
            save("best.pt", model)
        dev_encoded = [r for r in encoded["development"] if r is not None]
        dev_loss = evaluate_loss(model, dev_encoded, budget["batch_size"], pad, device) if dev_encoded else None
        item = {"epoch": epoch, "step": step, "checkpoint_sha256": epoch_checkpoint_sha256,
                "train_answer_loss": weighted_loss / supervised,
                "development_answer_loss": dev_loss, "development_loss_rows": len(dev_encoded),
                "development_loss_excluded": len(encoded["development"]) - len(dev_encoded),
                "development": development, "eligible": eligible, "best_epoch": best_epoch}
        history.append(item)
        write_json(output / "training-metrics.json", history)
        stale_epochs = 0 if eligible else stale_epochs + 1
        if stale_epochs >= budget.get("early_stop_patience", 1):
            stopping_reason = "no_eligible_raw_reading_gain"
            print("STOP: no eligible raw reading gain; no automatic extra epochs.", flush=True)
            break
    latest_confirmation = predict(model, tokenizer, data["confirmation"], output / "latest-confirmation-predictions.jsonl",
                                  budget["max_new_tokens"], cached, file_hash(output / "latest.pt"))
    latest_development = history[-1]["development"]
    train_probe, train_probe_audit = select_probe(data["train"], tokenizer, model.config.context_length)
    latest_train_probe = predict(model, tokenizer, train_probe, output / "latest-train-probe-predictions.jsonl",
        budget["max_new_tokens"], cached, file_hash(output / "latest.pt"), compare_decoding=True)
    proposals = []
    for row in read_jsonl(output / "latest-train-probe-predictions.jsonl"):
        if not row["expected_refusal"] and not row["score"]["task_pass"]:
            proposals.append({**row, "evidence": [{**e, "reviewed_content_sha256": snapshot_hash(e["content"])} for e in row["evidence"]],
                "model_answer": row["answer"], "approved": False,
                "review": {"approved_for_training": False, "reviewer": ""}})
    write_rows(output / "train-feedback-review-queue.jsonl", proposals)
    del optimizer
    selected = torch.load(output / "best.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(selected["model"], strict=True)
    del selected
    selected_confirmation = predict(model, tokenizer, data["confirmation"], output / "selected-confirmation-predictions.jsonl",
                                    budget["max_new_tokens"], cached, file_hash(output / "best.pt"))
    selected_sha256 = file_hash(output / "best.pt")
    summary = {"status": "ai04_repair_complete_awaiting_review_not_ai04_closed", "ai04_complete": False,
        "source": manifest["source"], "source_step": parent_step, "steps": step, "best_epoch": best_epoch,
        "completed_epochs": len(history), "planned_epochs": budget["epochs"], "stopping_reason": stopping_reason,
        "baseline_selected": best_epoch == 0, "baseline": baseline, "selected_development": selected_report,
        "latest_confirmation": latest_confirmation, "selected_confirmation": selected_confirmation,
        "latest_train_probe": latest_train_probe, "latest_train_probe_audit": train_probe_audit,
        "repair_policy_version": VERSION,
        "selection_policy": "answerable_gain_with_conversation_success_and_no_group_regression",
        "validation_coverage": manifest["validation_coverage"],
        "reference_coverage_complete": manifest["validation_coverage"]["complete"],
        "latest_proxy_thresholds_met": (manifest["validation_coverage"]["complete"]
            and latest_development["proxy_thresholds_met"] and latest_confirmation["proxy_thresholds_met"]),
        "selected_proxy_thresholds_met": (manifest["validation_coverage"]["complete"]
            and selected_report["proxy_thresholds_met"] and selected_confirmation["proxy_thresholds_met"]),
        "candidate_sha256": file_hash(output / "latest.pt"), "selected_sha256": selected_sha256,
        "cache_audit": cache_audit, "decoding": {"greedy": True, "kv_cache": cached, "guard_replaces_scored_answer": False},
        "training_precision": "bf16_autocast" if amp_enabled else "float32",
        "thresholds": {"answerable": 0.8, "conversation": 0.8, "refusal": 0.95},
        "validation_was_previously_exposed": True, "final_test_used": False,
        "human_scientific_review_complete": False, "release_ready": False,
        "external_urls_fetched": False, "automatic_self_training": False,
        "limitations": ["Exact source extraction is a conservative proxy, not a factuality certification.",
                        "Confirmation uses previously exposed validation entities, not an independent final test.",
                        "Generated feedback must be reviewed; no generated answer is automatically treated as truth.",
                        "This run measures supplied evidence, not end-to-end Hybrid RAG, images or persistent sessions."]}
    write_json(output / "source-repair-summary.json", summary)
    for name in ("tokenizer.json", "transformer.json"):
        shutil.copyfile(root / name, output / name)
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()})
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"Download: {output.with_suffix('.zip')}", flush=True)
    del model
    gc.collect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()
    run(args.bundle.resolve(), args.output, args.device, not args.no_cache)


if __name__ == "__main__":
    main()
