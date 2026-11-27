"""One bounded attempt from the pinned value-SFT standard, with paired comparisons."""

import argparse
from collections import Counter
from copy import deepcopy
import json
import hashlib
import math
from pathlib import Path
import random
import re
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.ai05_evaluation import write_json, write_rows
from biodiversity_ai.llm.evidence_curriculum_data import score_answer
from biodiversity_ai.llm.evidence_value_focus import batch_weights, encode_focused
from biodiversity_ai.llm.grounded_sources import is_refusal, source_response
from biodiversity_ai.llm.generated_repeat_training import generated_repeat_loss
from biodiversity_ai.llm.instruction_data import CITATION, read_jsonl
from biodiversity_ai.llm.source_assessment import assess
from biodiversity_ai.llm.source_context import input_view
from biodiversity_ai.llm.source_repair_data import CONVERSATION, metrics
from biodiversity_ai.llm.source_repair_training import generate_raw, validate_cache
from biodiversity_ai.llm.training_data import file_hash, records_hash
from biodiversity_ai.llm.value_learning import gradient_diagnostics, probe_batch, teacher_forced_diagnostics, training_phase, stage_learned

STANDARD_SHA256 = "22439c43c6b7ce5898ad988272ded9ca557304334fb345b31bce0478167303f7"
VERSION = "value-standard-tune-v4"


def stratified_probe(rows, limit, seed=3407):
    """Round-robin kind/facet, unique parents; never rank by model success."""
    groups = {}
    rng = random.Random(seed)
    for row in sorted(rows, key=lambda r: r["example_id"]):
        groups.setdefault((row["kind"], row.get("section", "refusal")), []).append(row)
    for bucket in groups.values():
        rng.shuffle(bucket)
    chosen, parents = [], set()
    while len(chosen) < limit:
        progress = False
        for key in sorted(groups):
            bucket = groups[key]
            while bucket and bucket[-1].get("parent_example_id", bucket[-1]["example_id"]) in parents:
                bucket.pop()
            if bucket and len(chosen) < limit:
                row = bucket.pop()
                chosen.append(row)
                parents.add(row.get("parent_example_id", row["example_id"]))
                progress = True
        if not progress:
            break
    return chosen


def encode_training(row, tokenizer, context):
    view = {**deepcopy(input_view(row)), "approved_answer": row["approved_answer"],
            "example_id": row["example_id"], "expected_refusal": row["expected_refusal"],
            "partition": row.get("partition"), "training_permitted": row.get("training_permitted"),
            "required_spans": row.get("required_spans", [])}
    if not view["required_spans"] and not row["expected_refusal"]:
        # Training labels only: emphasize factual numbers, never retrieve by them.
        view["required_spans"] = sorted(set(re.findall(
            r"(?<!\w)\d+(?:[.,]\d+)*(?!\w)", CITATION.sub("", row["approved_answer"]))))
    return encode_focused(view, tokenizer, context, value_weight=3, citation_weight=2)


def regression_free(candidate, baseline):
    for group in ("answerable", "conversation", "refusal"):
        if candidate[group]["cases"] != baseline[group]["cases"] or candidate[group]["passed"] < baseline[group]["passed"]:
            return False
    for grouping in ("by_kind", "by_section"):
        for name, bucket in baseline.get(grouping, {}).items():
            other = candidate.get(grouping, {}).get(name)
            if other is None or other["cases"] != bucket["cases"] or other["passed"] < bucket["passed"]:
                return False
    if candidate.get("pairs_passed", 0) < baseline.get("pairs_passed", 0):
        return False
    return (candidate["repeated"] <= baseline["repeated"]
            and candidate["valid_citation_answers"] >= baseline["valid_citation_answers"]
            and candidate["supported_answers"] >= baseline["supported_answers"]
            and all(candidate.get(field, 0) >= baseline.get(field, 0) for field in (
                "presented_supported_answers", "presented_answerable_passed", "presented_conversation_passed")))


def eligible(candidate, baseline, selected):
    # Both prompt/decoding arms are identical across checkpoints. A decoding-only
    # difference cannot qualify as a weight improvement.
    for part in ("real", "replay"):
        for arm in ("raw", "controlled"):
            if not all(regression_free(candidate[part][arm], ref[part][arm]) for ref in (baseline, selected)):
                return False
    def key(report):
        presented = tuple(report["real"][arm].get("presented_answerable_passed", 0) for arm in ("raw", "controlled"))
        return presented + tuple(report["real"][arm][group]["passed"]
                     for arm in ("raw", "controlled") for group in ("answerable", "conversation"))
    return key(candidate) > key(selected) and any(
        candidate["real"][arm]["answerable"]["passed"] > baseline["real"][arm]["answerable"]["passed"]
        and candidate["real"][arm]["conversation"]["passed"] > 0
        and candidate["real"][arm].get("presented_answerable_passed", 0) > baseline["real"][arm].get("presented_answerable_passed", 0)
        and candidate["real"][arm].get("presented_conversation_passed", 0) > 0 for arm in ("raw",))


def presented_support(row, answer, check, presentation):
    supported = bool(not row.get("synthetic") and not row["expected_refusal"] and not is_refusal(answer)
                     and presentation.get("accepted") is True and presentation.get("sources")
                     and presentation.get("answer") == answer)
    return {"presented_supported": supported,
            "presented_task_pass": supported and bool(check["task_pass"])}


def attach_contrastive(rows, encoded, tokenizer, context):
    """TRAIN-ONLY wrong-source ranking inputs, never positive factual targets."""
    if any(r.get("partition") != "train" or not r.get("training_permitted") for r in rows):
        raise ValueError("Contrastive pairs may only use permitted training records")
    donors = {}
    for row in rows:
        if not row["expected_refusal"] and len(input_view(row)["evidence"]) == 1:
            donors.setdefault(row.get("section"), []).append(row)
    count, usage = 0, Counter()
    for row, item in zip(rows, encoded):
        if row["expected_refusal"] or len(input_view(row)["evidence"]) != 1:
            continue
        original = input_view(row)["evidence"][0]
        candidates = sorted(donors.get(row.get("section"), []), key=lambda donor: (
            usage[input_view(donor)["evidence"][0]["document_id"]],
            hashlib.sha256((row["example_id"] + donor["example_id"]).encode()).hexdigest()))
        for donor in candidates:
            if set(donor["entity_ids"]) & set(row["entity_ids"]):
                continue
            source = deepcopy(input_view(donor)["evidence"][0])
            source["number"] = original["number"]
            if source_response(row["approved_answer"], [source])["accepted"]:
                continue
            negative = deepcopy(row)
            negative["model_input"] = {**deepcopy(input_view(row)), "evidence": [source]}
            try:
                encoded_negative = encode_training(negative, tokenizer, context)
            except ValueError:
                continue
            item["contrastive_input"] = encoded_negative
            usage[source["document_id"]] += 1
            count += 1
            break
    return count


def evaluate(model, tokenizer, rows, path, checkpoint_sha256, budget):
    results = {"raw": [], "controlled": []}
    with path.open("x", encoding="utf-8") as stream:
        for index, row in enumerate(rows, 1):
            record = {**row, "checkpoint_sha256": checkpoint_sha256}
            for arm, controls in (("raw", (0, 1.0)), ("controlled", (4, 1.1))):
                generated = generate_raw(model, tokenizer, row, budget, True, *controls)
                if row.get("synthetic"):
                    check = score_answer(row, generated["answer"])
                    check["model_refused"] = is_refusal(generated["answer"])
                    presentation = {"accepted": None, "reason": "synthetic_not_real_web_source", "sources": []}
                else:
                    check = assess(row, generated["answer"], generated["finish_reason"])
                    view = input_view(row)
                    presentation = source_response(generated["answer"], view["evidence"], view["question"], view.get("history", []))
                if generated["finish_reason"] == "prompt_exceeds_context":
                    check["task_pass"] = False
                numbers = set(CITATION.findall(generated["answer"]))
                available = {str(e["number"]) for e in input_view(row)["evidence"]}
                delivery = presented_support(row, generated["answer"], check, presentation)
                item = {**row, **generated, "score": check, "presentation": presentation, **delivery,
                        "citation_valid": bool(numbers and numbers <= available)}
                results[arm].append(item)
                record[arm] = {**generated, "score": check, "presentation": presentation, **delivery}
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            if index % 32 == 0 or index == len(rows):
                print(f"{path.stem}: {index}/{len(rows)}", flush=True)
    report = {}
    auxiliary_only = bool(rows) and all(r.get("auxiliary_training_task") for r in rows)
    for arm, predictions in results.items():
        pairs = {}
        for row in predictions:
            if row.get("pair_id") and not row["expected_refusal"]:
                pairs.setdefault(row["pair_id"], []).append(row["score"]["task_pass"])
        # Copy-only learning diagnostics have their own files and labels. They
        # never enter the main QA development/confirmation replacement decision.
        counted = [{**r, "auxiliary_training_task": False} for r in predictions] if auxiliary_only else predictions
        report[arm] = {**metrics(counted), "auxiliary_task_only": auxiliary_only,
            "pairs_passed": sum(len(values) == 2 and all(values) for values in pairs.values()),
            "repeated": sum(r.get("repetition_detected", False) for r in predictions),
            "supported_answers": sum(not r["expected_refusal"] and bool(r["score"].get("source_extract_verified")) for r in predictions),
            "presentation_metrics_applicable": any(not r.get("synthetic") for r in predictions),
            "presented_supported_answers": sum(r["presented_supported"] for r in predictions),
            "presented_answerable_passed": sum(r["presented_task_pass"] for r in predictions),
            "presented_conversation_passed": sum(r["presented_task_pass"] and r["kind"] in CONVERSATION for r in predictions),
            "valid_citation_answers": sum(not r["expected_refusal"] and r["citation_valid"] for r in predictions)}
    return report


def verify(root):
    manifest = json.loads((root / "value-standard-manifest.json").read_text(encoding="utf-8"))
    if manifest["version"] != VERSION or manifest["standard_sha256"] != STANDARD_SHA256:
        raise ValueError("This attempt must start at the pinned evidence-value-SFT latest.pt")
    required = {"checkpoint/standard.pt", "tokenizer.json", "transformer.json", "comparison-freeze.json",
                "data/original-validation.jsonl", "data/review-queue.jsonl"}
    required.update(f"data/{part}.jsonl" for part in (
        "train", "replay_train", "train_probe", "reading_copy", "reading_direct", "development", "confirmation", "replay_development", "replay_confirmation"))
    if not required <= manifest["files_sha256"].keys():
        raise ValueError("Incomplete standard comparison bundle")
    for name, digest in manifest["files_sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file() or file_hash(path) != digest:
            raise ValueError(f"Changed standard bundle file: {name}")
    if file_hash(root / "checkpoint/standard.pt") != STANDARD_SHA256:
        raise ValueError("Wrong baseline weights; no chaining from repair checkpoints")
    data = {part: list(read_jsonl(root / f"data/{part}.jsonl")) for part in manifest["records_sha256"]}
    if any(records_hash(rows) != manifest["records_sha256"][part] for part, rows in data.items()):
        raise ValueError("Frozen input snapshot changed")
    for part, rows in data.items():
        if not rows or any((r.get("partition") == "train" and r.get("training_permitted") is True) != (part in ("train", "replay_train", "train_probe", "reading_copy", "reading_direct")) for r in rows):
            raise ValueError("Train/evaluation permissions changed")
        if any(r.get("prompt_policy") is not None or input_view(r).get("prompt_policy") is not None for r in rows):
            raise ValueError("V3 uses the original value-SFT prompt only")
    training_by_id = {row["example_id"]: row for row in data["train"]}
    for row in data["train_probe"]:
        unannotated = {k: v for k, v in row.items() if k != "diagnostic_origin"}
        if unannotated != training_by_id.get(row["example_id"]):
            raise ValueError("Warmup probe differs from the actual training pool")
    for part in ("reading_copy", "reading_direct"):
        if any(row != training_by_id.get(row["example_id"]) for row in data[part]):
            raise ValueError("Curriculum targets differ from permitted training rows")
    if (not 192 <= manifest["budget"]["max_steps"] <= 300
            or manifest["budget"]["warmup_steps"] != 192
            or manifest["budget"].get("curriculum_stage_steps") != 64
            or manifest["budget"]["evaluate_every"] != 64
            or manifest["budget"]["micro_batch"] != 2
            or manifest["budget"]["learning_rate"] != 1e-5
            or manifest["budget"].get("warmup_learning_rate") != 5e-5
            or manifest["budget"].get("warmup_objective") != "weighted_ce_with_generated_repeat"
            or manifest["budget"].get("generated_repeat_every") != 8
            or manifest["budget"].get("generated_repeat_max_tokens") != 96
            or manifest["budget"].get("generated_repeat_weight") != 0.05):
        raise ValueError("Use the fixed three-stage curriculum, at most 300 steps")
    freeze = json.loads((root / "comparison-freeze.json").read_text(encoding="utf-8"))
    if (freeze["partitions"] != manifest["records_sha256"] or freeze["standard_sha256"] != STANDARD_SHA256
            or freeze["max_new_tokens"] != manifest["budget"]["max_new_tokens"]):
        raise ValueError("Comparison freeze changed")
    code = freeze.get("scoring_code_sha256", {})
    if not code or any(file_hash(Path(__file__).parent / name) != digest for name, digest in code.items()):
        raise ValueError("Runtime differs from the frozen scoring/training code")
    for part, digest in manifest["preserved_v3_partitions_sha256"].items():
        if records_hash(data[part]) != digest:
            raise ValueError("Original comparison data changed")
    reference = manifest.get("comparison_reference")
    if reference and (freeze.get("comparison_reference") != reference
                      or manifest["files_sha256"].get(reference["path"]) != reference["sha256"]):
        raise ValueError("Comparison reference changed")
    return manifest, data


def run(root, output, device_name="cuda"):
    import torch
    from torch.nn import functional as F
    from biodiversity_ai.llm.instruction_training import atomic_save, batch_tensors, load_model

    manifest, data = verify(root)
    if output.exists() or output.with_suffix(".zip").exists() or output.resolve().is_relative_to(root.resolve()):
        raise ValueError("Choose a fresh output outside the input bundle")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU")
    torch.manual_seed(manifest["seed"])
    model, tokenizer, checkpoint = load_model(root / "checkpoint/standard.pt", root / "transformer.json", root / "tokenizer.json", device)
    parent_step = checkpoint["step"]
    del checkpoint
    teacher, _, teacher_checkpoint = load_model(root / "checkpoint/standard.pt", root / "transformer.json", root / "tokenizer.json", device)
    del teacher_checkpoint
    teacher.eval().requires_grad_(False)
    reference_model = None
    if manifest.get("comparison_reference"):
        reference_model, _, reference_checkpoint = load_model(
            root / manifest["comparison_reference"]["path"], root / "transformer.json", root / "tokenizer.json", device)
        del reference_checkpoint
        reference_model.eval().requires_grad_(False)
    model.eval()
    cache_audit = validate_cache(model, tokenizer, data["train"][0])
    encoded = {part: [encode_training(r, tokenizer, model.config.context_length) for r in data[part]]
               for part in ("train_probe", "reading_copy", "reading_direct") if part in data}
    contrastive_pairs = {"train": None, "train_probe": 0}
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Missing PAD")
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    shutil.copytree(root / "data", output / "data")
    shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("tokenizer.json", "transformer.json"):
        shutil.copyfile(root / name, output / name)
    shutil.copyfile(root / "comparison-freeze.json", output / "comparison-freeze.json")
    shutil.copyfile(root / "checkpoint/standard.pt", output / "standard.pt")
    budget = manifest["budget"]
    def measure(tag, digest, real="development", replay="replay_development", original_prompt=False, evaluated_model=None):
        def rows(part):
            if not original_prompt:
                return data[part]
            result = deepcopy(data[part])
            for row in result:
                row.pop("prompt_policy", None)
                if "model_input" in row:
                    row["model_input"].pop("prompt_policy", None)
            return result
        evaluated_model = model if evaluated_model is None else evaluated_model
        measured = {}
        for name, part in (("real", real), ("replay", replay)):
            snapshot = rows(part)
            measured[name] = evaluate(evaluated_model, tokenizer, snapshot,
                output / f"{tag}-{name}.jsonl", digest, budget["max_new_tokens"])
            diagnostic = teacher_forced_diagnostics(evaluated_model, tokenizer,
                [encode_training(r, tokenizer, model.config.context_length) for r in snapshot], pad, device)
            for group in ("answerable", "refusal"):
                nll = diagnostic[group]["nll"]
                diagnostic[group]["answer_token_perplexity"] = math.exp(min(nll, 80)) if nll is not None else None
            write_json(output / f"{tag}-{name}-teacher-forced.json", diagnostic)
            measured[name]["teacher_forced"] = {group: diagnostic[group] for group in ("answerable", "refusal")}
        return measured
    # Defer held-out generation until the small TRAIN task is demonstrably learned.
    baseline = baseline_confirmation = baseline_original = baseline_original_confirmation = None
    reference_development = reference_confirmation = None
    train_before = evaluate(model, tokenizer, data["train_probe"], output / "baseline-train-probe.jsonl", STANDARD_SHA256, budget["max_new_tokens"])
    write_json(output / "baseline-teacher-forced.json", teacher_forced_diagnostics(
        model, tokenizer, encoded["train_probe"], pad, device))
    selected, selected_step = baseline, 0
    shutil.copyfile(root / "checkpoint/standard.pt", output / "best.pt")
    optimizer = torch.optim.AdamW(model.parameters(), lr=budget["learning_rate"], weight_decay=0.01)
    checkpoint_manifest = {"revision": VERSION, "parent_checkpoint_sha256": STANDARD_SHA256,
        "parent_step": parent_step, "prompt_version": "stac-evidence-history-v1", "prompt_policy": None,
        "config_sha256": file_hash(root / "transformer.json"), "tokenizer_sha256": file_hash(root / "tokenizer.json"),
        "test_used": False, "release_ready": False}
    def save(name, step):
        atomic_save({"model": model.state_dict(), "manifest": checkpoint_manifest, "step": step}, output / name)
    rng, history = random.Random(manifest["seed"]), []
    repeat_summary = {"rollouts": 0, "repeat_candidates": 0, "updates_with_negatives": 0}
    exposure = Counter()
    stop_reason = "bounded_budget_finished"
    for step in range(1, budget["max_steps"] + 1):
        model.train()
        optimizer.zero_grad(set_to_none=True)
        losses = []
        warmup = step <= budget["warmup_steps"]
        for group in optimizer.param_groups:
            group["lr"] = budget["warmup_learning_rate"] if warmup else budget["learning_rate"]
        # Copy -> direct QA -> conversation, with raw rollout negatives from step 8.
        pool, local_step = training_phase(step, budget)
        probe_chosen = probe_batch(encoded[pool], local_step, 8, manifest["seed"]) if warmup else None
        for micro, replay in enumerate((False, False, False, False) if warmup else (False, False, False, True)):
            chosen = (probe_chosen[micro * 2:micro * 2 + 2] if warmup else
                      rng.choices(encoded["replay_train" if replay else pool], k=budget["micro_batch"]))
            if warmup:
                exposure.update(pool + ":" + r["example_id"] for r in chosen)
            x, y = batch_tensors(chosen, pad, device)
            logits, _ = model(x)
            loss, parts = model.evidence_objective(logits, y, batch_weights(chosen, y), x)
            kd = logits.sum() * 0
            contrastive = logits.sum() * 0
            if replay:
                with torch.inference_mode():
                    reference, _ = teacher(x)
                    teacher_probs = reference[y != -100].float().softmax(-1)
                # Clone makes the inference tensor safe for autograd consumers.
                kd = F.kl_div(logits[y != -100].float().log_softmax(-1), teacher_probs.clone(), reduction="batchmean")
            elif not warmup and any("contrastive_input" in item for item in chosen):
                indices = [i for i, item in enumerate(chosen) if "contrastive_input" in item]
                nx, ny = batch_tensors([chosen[i]["contrastive_input"] for i in indices], pad, device)
                wrong_logits, _ = model(nx)
                def nll(values, targets):
                    losses = F.cross_entropy(values.transpose(1, 2), targets, ignore_index=-100, reduction="none")
                    return losses.sum(1) / (targets != -100).sum(1)
                correct_nll = nll(logits[indices], y[indices])
                wrong_nll = nll(wrong_logits, ny)
                contrastive = F.relu(0.3 + correct_nll - wrong_nll).mean()
            objective = loss + 0.2 * kd + 0.1 * contrastive
            if not torch.isfinite(objective):
                raise ValueError("Non-finite grounding objective")
            (objective / 4).backward()
            losses.append({"loss": float(loss.detach()), "anchor_kl": float(kd.detach()),
                           "gold_repeat_ul": float(parts["repeat_unlikelihood"]), "gold_repeat_candidates": parts["repeat_candidates"],
                           "contrastive": float(contrastive.detach()), "replay": replay})
        if step % budget["generated_repeat_every"] == 0:
            positive_rows = [r for r in data[pool] if not r["expected_refusal"]]
            rollout_row = probe_batch(positive_rows, max(1, local_step // budget["generated_repeat_every"]),
                                      1, manifest["seed"])[0]
            repeat_loss, repeat_audit = generated_repeat_loss(model, tokenizer, rollout_row, budget["generated_repeat_max_tokens"])
            repeat_audit["step"] = step
            repeat_audit["training_phase"] = pool
            repeat_audit["checkpoint_origin_sha256"] = STANDARD_SHA256
            repeat_summary["rollouts"] += 1
            repeat_summary["repeat_candidates"] += repeat_audit["repeat_candidates"]
            if repeat_loss is not None:
                if not torch.isfinite(repeat_loss):
                    raise ValueError("Non-finite free-running repetition loss")
                (budget["generated_repeat_weight"] * repeat_loss).backward()
                repeat_summary["updates_with_negatives"] += 1
                repeat_audit["unlikelihood"] = float(repeat_loss.detach())
            else:
                repeat_audit["unlikelihood"] = 0.0
            with (output / "train-repeat-negatives.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(repeat_audit, ensure_ascii=False) + "\n")
            print(json.dumps({"step": step, "generated_repeat": repeat_audit}, ensure_ascii=False), flush=True)
        gradients = gradient_diagnostics(model) if step == 1 or step % 10 == 0 or step == budget["warmup_steps"] else None
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
        parameter_before = model.blocks[0].attention.in_proj_weight.detach().clone() if gradients is not None else None
        optimizer.step()
        if gradients is not None:
            update = {"step": step, "phase": pool, "learning_rate": optimizer.param_groups[0]["lr"],
                      "loss": losses, "gradient_norm_before_clip": float(norm), "gradient_norm_by_group": gradients,
                      "first_attention_weight_update_l2": float((model.blocks[0].attention.in_proj_weight.detach() - parameter_before).float().norm())}
            with (output / "optimizer-diagnostics.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(update) + "\n")
            print(json.dumps(update), flush=True)
        if step == budget["warmup_steps"] or step % budget["evaluate_every"] == 0 or step == budget["max_steps"]:
            model.eval()
            save("latest.pt", step)
            digest = file_hash(output / "latest.pt")
            learned, stage_report = True, None
            if warmup:
                tag = f"stage-{step}-{pool}"
                stage_report = evaluate(model, tokenizer, data[pool], output / f"{tag}.jsonl", digest, budget["max_new_tokens"])
                write_json(output / f"{tag}-teacher-forced.json", teacher_forced_diagnostics(
                    model, tokenizer, encoded[pool], pad, device))
                write_json(output / f"{tag}-exposure.json", {"examples": dict(exposure),
                    "minimum": min(exposure.values()), "maximum": max(exposure.values()),
                    "unique_phase_examples": sum(key.startswith(pool + ":") for key in exposure),
                    "expected_phase_examples": len(encoded[pool])})
                learned = stage_learned(stage_report)
            # AI05 gets the same development comparison even if a TRAIN gate
            # fails. No gate failure is relabeled as successful model learning.
            if baseline is None:
                baseline = measure("baseline-development", STANDARD_SHA256, evaluated_model=teacher)
                baseline_original = baseline
                selected = baseline
                if reference_model is not None:
                    reference_development = measure("reference-v3.1-development", manifest["comparison_reference"]["sha256"], evaluated_model=reference_model)
            current = measure(f"step-{step}-development", digest)
            accepted = (eligible(current, baseline, selected)
                        and (reference_development is None or eligible(current, reference_development, reference_development)))
            if accepted:
                selected, selected_step = current, step
                save("best.pt", step)
            history.append({"step": step, "phase": pool, "stage_learned": learned,
                            "stage_train_report": stage_report, "development": current, "eligible": accepted})
            write_json(output / "training-metrics.json", history)
            if not learned:
                stop_reason = f"{pool}_not_learned_no_next_stage"
                break
            if step == budget["warmup_steps"] and step < budget["max_steps"]:
                for part in ("train", "replay_train"):
                    encoded[part] = [encode_training(r, tokenizer, model.config.context_length) for r in data[part]]
                contrastive_pairs["train"] = attach_contrastive(
                    data["train"], encoded["train"], tokenizer, model.config.context_length)
            if not warmup and not accepted:
                stop_reason = "no_eligible_development_gain"
                break
    model.eval()
    latest_sha = file_hash(output / "latest.pt")
    latest_confirmation = selected_confirmation = None
    if selected_step > 0:
        baseline_confirmation = measure("baseline-confirmation", STANDARD_SHA256,
            "confirmation", "replay_confirmation", evaluated_model=teacher)
        baseline_original_confirmation = baseline_confirmation
        if reference_model is not None:
            reference_confirmation = measure("reference-v3.1-confirmation", manifest["comparison_reference"]["sha256"],
                "confirmation", "replay_confirmation", evaluated_model=reference_model)
    selected_checkpoint = torch.load(output / "best.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(selected_checkpoint["model"], strict=True)
    del selected_checkpoint
    selected_sha = file_hash(output / "best.pt")
    if selected_step > 0:
        # Only the development-selected weights are allowed to consume confirmation.
        selected_confirmation = measure("selected-confirmation", selected_sha, "confirmation", "replay_confirmation")
        if selected_sha == latest_sha:
            latest_confirmation = selected_confirmation
    relative_gain = (selected_step > 0 and eligible(selected_confirmation, baseline_confirmation, baseline_confirmation)
        and (reference_confirmation is None or eligible(selected_confirmation, reference_confirmation, reference_confirmation))
        and all(regression_free(selected_confirmation[part][arm], baseline_original_confirmation[part][arm])
                for part in ("real", "replay") for arm in ("raw", "controlled")))
    development_candidate = {"step": selected_step, "sha256": selected_sha,
                             "development": selected, "confirmation": selected_confirmation}
    # Confirmation never searches another epoch. It can reject the proposed
    # replacement; in that case best.pt is restored byte-for-byte to the standard.
    if selected_step > 0 and not relative_gain:
        shutil.copyfile(output / "best.pt", output / "development-best.pt")
        shutil.copyfile(output / "standard.pt", output / "best.pt")
        selected_step, selected_sha = 0, STANDARD_SHA256
        selected, selected_confirmation = baseline, baseline_confirmation
    summary = {"version": VERSION, "standard_sha256": STANDARD_SHA256, "parent_step": parent_step,
        "optimizer_steps": step, "selected_step": selected_step, "baseline_preserved": selected_step == 0,
        "latest_sha256": latest_sha, "selected_sha256": selected_sha, "stopping_reason": stop_reason,
        "baseline_development": baseline, "selected_development": selected,
        "development_candidate": development_candidate,
        "baseline_original_prompt_development": baseline_original,
        "baseline_original_prompt_confirmation": baseline_original_confirmation,
        "baseline_confirmation": baseline_confirmation, "latest_confirmation": latest_confirmation,
        "comparison_reference": manifest.get("comparison_reference"),
        "reference_development": reference_development, "reference_confirmation": reference_confirmation,
        "better_than_standard_and_reference": relative_gain,
        "selected_confirmation": selected_confirmation, "relative_gain_on_both_frozen_probes": relative_gain,
        "reference_coverage": manifest["reference_coverage"], "cache_audit": cache_audit, "contrastive_pairs": contrastive_pairs,
        "generated_repeat_training": repeat_summary,
        "warmup_objective": budget["warmup_objective"], "prompt_policy": None,
        "development_measured": baseline is not None,
        "confirmation_measured": baseline_confirmation is not None,
        "release_ready": False, "ai04_complete": False, "final_test_used": False,
        "confirmation_previously_exposed": True, "human_factual_accuracy": None,
        "application_images_and_memory_tested": False,
        "notes": ["Same frozen prompts/evidence/targets and decoding for baseline/candidate.",
                  "Controlled decoding is separate from raw model performance.",
                  "Reference quarantine remains visible; relative gain is not 80% factual accuracy.",
                  "Confirmation does not select a checkpoint; no retries or automatic chaining."]}
    write_json(output / "value-standard-summary.json", summary)
    write_json(output / "ai05-comparison.json", {
        "standard_sha256": STANDARD_SHA256, "comparison_reference": manifest.get("comparison_reference"),
        "baseline_development": baseline, "reference_development": reference_development,
        "candidate_development_history": history, "selected_development": selected,
        "baseline_confirmation": baseline_confirmation, "reference_confirmation": reference_confirmation,
        "selected_confirmation": selected_confirmation, "better_than_standard_and_reference": relative_gain,
        "baseline_preserved": selected_step == 0, "human_factual_accuracy": None,
        "test_used": False, "end_to_end_hybrid_rag_tested": False,
        "limitations": ["QA scores are exact-reference/source-support proxies, not human factual accuracy.",
                        "Perplexity covers answer tokens with gold prefixes, excluding prompt tokens.",
                        "Development/confirmation were previously exposed; no independent final test was used."]})
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()})
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps({"optimizer_steps": step, "selected_step": selected_step, "stopping_reason": stop_reason,
                      "relative_gain": relative_gain, "download": str(output.with_suffix('.zip'))}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args()
    run(args.bundle.resolve(), args.output, args.device)


if __name__ == "__main__":
    main()
