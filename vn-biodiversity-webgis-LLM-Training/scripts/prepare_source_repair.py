"""Prepare diagnostic-first work; never run a model locally."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.ai05_evaluation import write_json, write_rows
from biodiversity_ai.llm.grounded_sources import source_response
from biodiversity_ai.llm.instruction_data import PROMPT_VERSION, read_jsonl
from biodiversity_ai.llm.source_context import encode_source_example, input_view, pack_context
from biodiversity_ai.llm.source_protocol import (
    apply_reference_reviews, evaluation_freeze, reference_review_templates, scoring_fingerprint,
    select_probe, validate_training_gate,
)
from biodiversity_ai.llm.source_repair_data import (
    VERSION, donor_audit, entity_set, make_examples, metrics, prepare_records, reviewed_feedback,
    score_prediction, split_validation, validate_separation, validation_coverage,
)
from biodiversity_ai.llm.training_data import file_hash, records_hash
from prepare_ai05_evaluation import verified_archive


def load_diagnostic_gate(path):
    with ZipFile(path) as archive:
        verified_archive(archive, ("diagnostic-gate.json", "probe-raw-predictions.jsonl", "probe-inputs.jsonl"))
        gate = json.loads(archive.read("diagnostic-gate.json"))
        predictions = [json.loads(line) for line in archive.read("probe-raw-predictions.jsonl").decode().splitlines() if line.strip()]
        inputs = [json.loads(line) for line in archive.read("probe-inputs.jsonl").decode().splitlines() if line.strip()]
    if records_hash(inputs) != gate["inputs"]["probe_records_sha256"]:
        raise ValueError("Diagnostic input snapshot changed")
    original_by_id = {r["example_id"]: r for r in inputs}
    if {r["example_id"] for r in predictions} != set(original_by_id):
        raise ValueError("Diagnostic prediction IDs do not match the input probe")
    for prediction in predictions:
        original = original_by_id[prediction["example_id"]]
        for field in ("question", "history", "evidence", "model_input", "approved_answer", "expected_answer",
                      "expected_refusal", "entity_ids", "kind", "parent_example_id", "context_audit", "reference_audit"):
            if prediction.get(field) != original.get(field):
                raise ValueError(f"Diagnostic inputs/references changed in predictions: {field}")
    if len({r["example_id"] for r in predictions}) != len(predictions):
        raise ValueError("Duplicate diagnostic predictions")
    if {r["checkpoint_sha256"] for r in predictions} != {gate["inputs"]["checkpoint_sha256"]}:
        raise ValueError("Diagnostic predictions belong to another checkpoint")
    measured = metrics([{**r, "score": score_prediction(r, r["answer"])} for r in predictions])
    for group in ("answerable", "conversation", "refusal"):
        if measured[group] != gate["raw_metrics"][group]:
            raise ValueError("Diagnostic metrics disagree with saved raw answers")
    return gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--research-archive", type=Path, required=True)
    parser.add_argument("--mode", choices=("diagnostic", "train"), default="diagnostic")
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--feedback", type=Path)
    parser.add_argument("--reference-review", type=Path)
    parser.add_argument("--evaluation-lock", type=Path)
    parser.add_argument("--diagnostic-archive", type=Path)
    args = parser.parse_args()
    if not 1 <= args.epochs <= 5:
        parser.error("Choose a bounded budget of 1 to 5 epochs")
    if args.mode == "train" and not args.diagnostic_archive:
        parser.error("Large training requires --diagnostic-archive; start with diagnostic mode")
    root = args.project_root.resolve()
    from tokenizers import Tokenizer
    with ZipFile(args.research_archive) as archive:
        checksums = verified_archive(archive, ("latest.pt", "transformer.json", "tokenizer.json", "data/train.jsonl",
                                               "input-manifest.json", "source-repair-summary.json"))
        source_input = json.loads(archive.read("input-manifest.json"))
        source_summary = json.loads(archive.read("source-repair-summary.json"))
        if source_input.get("run_type") != "real_source_repair_v1" or source_summary["candidate_sha256"] != checksums["latest.pt"]:
            raise ValueError("Choose the latest source-repair RESULT zip and its training snapshot")
        source_pool = [json.loads(line) for line in archive.read("data/train.jsonl").decode().splitlines() if line.strip()]
        if records_hash(source_pool) != source_input["data_audit"]["train"]["records_sha256"]:
            raise ValueError("Checkpoint training pool differs from original manifest")
        tokenizer = Tokenizer.from_str(archive.read("tokenizer.json").decode("utf-8"))
        config = json.loads(archive.read("transformer.json"))
    context, answer_budget = config["generator"]["context_length"], 192
    probe, probe_audit = select_probe(source_pool, tokenizer, context)
    if not probe:
        raise ValueError("No eligible checkpoint-training diagnostic cases")
    train_path = root / "artifacts/sft/v0.1.0/train-v2-curated-review-v2.jsonl"
    validation_path = root / "artifacts/sft/v0.1.0/validation-v2-review.jsonl"
    train_raw, original_validation = list(read_jsonl(train_path)), list(read_jsonl(validation_path))
    corrections = list(read_jsonl(args.reference_review)) if args.reference_review else []
    validation_raw, change_log = apply_reference_reviews(original_validation, corrections)
    validate_separation(train_raw, validation_raw)
    feedback = reviewed_feedback(list(read_jsonl(args.feedback)) if args.feedback else [], entity_set(train_raw), entity_set(validation_raw))
    train_raw = [*train_raw, *feedback]
    validate_separation(train_raw, validation_raw)
    train, train_queue = prepare_records(train_raw, "train")
    validation, validation_queue = prepare_records(validation_raw, "validation")
    paths = {p: root / f"datasets/v0.1.0/{p}/documents.jsonl" for p in ("train", "validation")}
    documents = {p: list(read_jsonl(path)) for p, path in paths.items()}
    partitions = {"train": train, **split_validation(validation, documents["validation"])}
    data, context_queue, chunk_cache = {}, [], {}
    for part, rows in partitions.items():
        examples = make_examples(rows, "train" if part == "train" else "validation",
                                 documents["train" if part == "train" else "validation"])
        data[part] = []
        for row in examples:
            packed = pack_context(row, tokenizer, context, answer_budget, chunk_cache)
            view = input_view(packed)
            invalid = (encode_source_example(packed, tokenizer, context) is None
                       or packed["context_audit"]["overflow"] or not packed["context_audit"]["all_sources_retained"]
                       or (not row["expected_refusal"] and not packed["reference_audit"]["fits_generation_budget"])
                       or (not row["expected_refusal"] and not source_response(row["approved_answer"], view["evidence"])["accepted"]))
            if part == "train" and invalid:
                context_queue.append({"example_id": row["example_id"], "partition": "train",
                                      "reasons": ["reference_not_supported_in_question_selected_context"], "row": packed})
            else:
                data[part].append(packed)
        if not data[part]:
            raise ValueError(f"Empty prepared partition: {part}")
    coverage = validation_coverage(original_validation, [*data["development"], *data["confirmation"]], validation_queue)
    if coverage["missing_parent_ids"] or coverage["unaccounted_original_refusal_ids"]:
        raise ValueError("Original validation rows were silently omitted")
    audits = {part: donor_audit(rows) for part, rows in data.items()}
    freeze = evaluation_freeze(data, coverage, audits, records_hash(original_validation), records_hash(change_log))
    if args.evaluation_lock and json.loads(args.evaluation_lock.read_text(encoding="utf-8")) != freeze:
        raise ValueError("Evaluation lock changed; do not silently change data, references, donors or scoring")
    name = "stac-bot-source-" + args.mode + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = root / "artifacts/kaggle" / name
    output.mkdir(parents=True, exist_ok=False)
    shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (output / "checkpoint").mkdir()
    (output / "data").mkdir()
    with ZipFile(args.research_archive) as archive:
        for member, target in (("latest.pt", "checkpoint/source.pt"), ("transformer.json", "transformer.json"), ("tokenizer.json", "tokenizer.json")):
            with archive.open(member) as original, (output / target).open("xb") as destination:
                shutil.copyfileobj(original, destination)
            if file_hash(output / target) != checksums[member]:
                raise ValueError("Source result changed during packaging")
    for part, rows in data.items():
        write_rows(output / f"data/{part}.jsonl", rows)
    write_rows(output / "data/diagnostic-probe.jsonl", probe)
    write_rows(output / "data/original-validation.jsonl", original_validation)
    write_rows(output / "data/adjudicated-validation.jsonl", validation_raw)
    write_rows(output / "data/reference-changes.jsonl", change_log)
    write_rows(output / "data/reference-review-template.jsonl", reference_review_templates(validation_queue))
    write_rows(output / "data/review-queue.jsonl", [*train_queue, *context_queue, *validation_queue])
    write_json(output / "evaluation-freeze.json", freeze)
    cell = (root / "scripts/run_source_repair_kaggle.py").read_text(encoding="utf-8")
    (output / "RUN_KAGGLE_CELL.py").write_text(cell.replace("BUNDLE_ID = None", f"BUNDLE_ID = {name!r}"), encoding="utf-8")
    report = {"run_type": "real_source_repair_v1", "repair_policy_version": VERSION,
        "bundle_id": name, "mode": args.mode, "ai04_complete": False, "seed": source_input["seed"],
        "prompt_version": PROMPT_VERSION, "source": {"archive_filename": args.research_archive.name,
            "archive_member": "latest.pt", "sha256": checksums["latest.pt"]},
        "checkpoint_training_pool_sha256": records_hash(source_pool), "diagnostic_probe_sha256": records_hash(probe),
        "diagnostic_probe_audit": probe_audit, "scoring_code_sha256": scoring_fingerprint(),
        "evaluation_freeze_sha256": file_hash(output / "evaluation-freeze.json"), "evaluation_ready": freeze["ready"],
        "training_data_ready": (sum(not r["expected_refusal"] and not r.get("auxiliary_training_task") for r in data["train"]) >= 16
                                and sum(r["expected_refusal"] for r in data["train"]) >= 4),
        "validation_coverage": coverage, "donor_audit": audits,
        "validation_quarantine_rows": len(validation_queue), "training_quarantine_rows": len(train_queue),
        "training_context_exclusions": len(context_queue),
        "data_audit": {p: {"rows": len(rows), "entities": len(entity_set(rows)), "records_sha256": records_hash(rows),
                           "by_kind": dict(Counter(r["kind"] for r in rows))} for p, rows in data.items()},
        "source_review_inputs": {"train": file_hash(train_path), "validation": file_hash(validation_path),
                                 "reference_review": file_hash(args.reference_review) if args.reference_review else None,
                                 "feedback": file_hash(args.feedback) if args.feedback else None},
        "source_document_inputs": {p: file_hash(path) for p, path in paths.items()},
        "reference_change_log_sha256": records_hash(change_log), "feedback_rows_imported": len(feedback),
        "budget": {"epochs": args.epochs, "batch_size": 4, "accumulate": 4,
                   "learning_rate": 0.00002, "max_new_tokens": answer_budget, "early_stop_patience": 1},
        "training_executed": False, "final_test_opened": False, "validation_previously_exposed": True}
    if args.mode == "train":
        gate = load_diagnostic_gate(args.diagnostic_archive)
        validate_training_gate(gate, report)
        write_json(output / "diagnostic-gate.json", gate)
    report["files_sha256"] = {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()}
    write_json(output / "source-repair-manifest.json", report)
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps({"mode": args.mode, "source": report["source"], "probe": probe_audit,
        "coverage": coverage, "evaluation_ready": freeze["ready"], "donor_audit": {
            p: {k: v for k, v in a.items() if k != "source_counts"} for p, a in audits.items()}}, ensure_ascii=False, indent=2))
    print(f"ONE INPUT ZIP: {output.with_suffix('.zip')}")
    print(f"KAGGLE CELL: {output / 'RUN_KAGGLE_CELL.py'}")
    print(f"REFERENCE REVIEW: {output / 'data/reference-review-template.jsonl'}")
    print("No local training/inference. Diagnostic mode performs zero optimizer steps on Kaggle.")


if __name__ == "__main__":
    main()
