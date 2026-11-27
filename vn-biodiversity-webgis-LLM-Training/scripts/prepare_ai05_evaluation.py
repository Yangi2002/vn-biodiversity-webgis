"""Package both explicit checkpoints and frozen development data for AI05 only."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.ai05_evaluation import write_json, write_rows
from biodiversity_ai.llm.evidence_curriculum_data import make_partition, validate_partitions
from biodiversity_ai.llm.evidence_reading import reading_cases
from biodiversity_ai.llm.instruction_data import read_jsonl, screening_reasons
from biodiversity_ai.llm.training_data import file_hash


def verified_archive(archive, required):
    names = archive.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Duplicate archive entries")
    checksums = json.loads(archive.read("checksums.json"))
    for name in required:
        digest = hashlib.sha256()
        with archive.open(name) as stream:
            for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != checksums.get(name):
            raise ValueError(f"Research archive checksum mismatch: {name}")
    return checksums


def review_archives(candidate_path, baseline_path=None):
    baseline_path = baseline_path or candidate_path
    for path in (candidate_path, baseline_path):
        if not path.is_file():
            raise FileNotFoundError(f"Select an existing research ZIP: {path}")
    with ZipFile(baseline_path) as baseline, ZipFile(candidate_path) as candidate:
        embedded_baseline = baseline_path.resolve() == candidate_path.resolve()
        base_summary_file = "curriculum-revision-summary.json" if embedded_baseline else "curriculum-summary.json"
        base_hashes = verified_archive(baseline, ("best.pt", "transformer.json", "tokenizer.json",
                                                  base_summary_file, "input-manifest.json"))
        candidate_hashes = verified_archive(candidate, ("latest.pt", "transformer.json", "tokenizer.json",
                                                        "curriculum-revision-summary.json", "input-manifest.json"))
        base_summary = json.loads(baseline.read(base_summary_file))
        candidate_summary = json.loads(candidate.read("curriculum-revision-summary.json"))
        base_input = json.loads(baseline.read("input-manifest.json"))
        candidate_input = json.loads(candidate.read("input-manifest.json"))
        if not embedded_baseline and base_input.get("run_type") != "evidence_curriculum_sft_v1":
            raise ValueError("Baseline must be the STANDARD curriculum result ZIP")
        if (candidate_input.get("run_type") != "evidence_value_sft_v1"
                or candidate_summary.get("variant") != "value_focus_v1"):
            raise ValueError("Candidate must be the value-SFT result ZIP")
        if base_summary["candidate_sha256"] != base_hashes["best.pt"]:
            raise ValueError("Standard checkpoint differs from its summary")
        if embedded_baseline and (candidate_summary.get("baseline_selected") is not True
                                  or candidate_summary.get("best_step") != 0):
            raise ValueError("Embedded best.pt is no longer the preserved step-zero baseline; supply --baseline-archive")
        if not embedded_baseline and candidate_summary["parent_checkpoint_sha256"] != base_hashes["best.pt"]:
            raise ValueError("Value-SFT did not descend from this standard baseline")
        for name in ("transformer.json", "tokenizer.json"):
            if candidate_hashes[name] != base_hashes[name]:
                raise ValueError(f"Incompatible model/tokenizer: {name}")
        if candidate_hashes["latest.pt"] == base_hashes["best.pt"]:
            raise ValueError("Candidate is byte-identical to baseline")
        audit = base_input["baseline_data_audit"] if embedded_baseline else base_input["data_audit"]
        data = {}
        for part in ("train", "validation", "assessment"):
            count = audit["partitions"][part]["rows"]
            if count < 48 or count % 24:
                raise ValueError("Unknown curriculum group layout")
            data[part] = make_partition(part, count // 24, base_input["seed"])
        if validate_partitions(data) != audit or candidate_input.get("baseline_data_audit") != audit:
            raise ValueError("Frozen curriculum changed between source runs")
        report = {"candidate": {"archive_filename": candidate_path.name, "archive_member": "latest.pt",
                                 "sha256": candidate_hashes["latest.pt"],
                                 "training_selected_best_was_baseline": candidate_summary["baseline_selected"]},
                  "baseline": {"archive_filename": baseline_path.name, "archive_member": "best.pt",
                                "sha256": base_hashes["best.pt"], "preserved_step_zero": embedded_baseline,
                                "original_standard_checkpoint_sha256": candidate_summary["parent_checkpoint_sha256"]},
                  "data_audit": audit, "seed": base_input["seed"],
                  "assessment_previously_exposed": True, "training_executed": False}
    return report, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--candidate-archive", type=Path, required=True)
    parser.add_argument("--baseline-archive", type=Path)
    args = parser.parse_args()
    root = args.project_root.resolve()
    report, data = review_archives(args.candidate_archive, args.baseline_archive)
    real_path = root / "artifacts/sft/v0.1.0/validation-v2-review.jsonl"
    real, excluded = [], []
    for row in read_jsonl(real_path):
        if row.get("partition") != "validation":
            raise ValueError("Real-source file must contain validation only")
        reasons = screening_reasons(row)
        if reasons:
            excluded.append({"example_id": row["example_id"], "reasons": reasons})
        else:
            real.append(row)
    if not real:
        raise ValueError("No screened real-source validation rows")
    for name in ("documents.jsonl", "examples.jsonl"):
        if not (root / "datasets/v0.1.0/validation" / name).is_file():
            raise FileNotFoundError(name)
    output = root / "artifacts/kaggle" / ("stac-bot-ai05-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    output.mkdir(parents=True, exist_ok=False)
    shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for folder in ("checkpoints", "evaluation", "dataset/validation"):
        (output / folder).mkdir(parents=True)
    for archive_path, member, target in ((args.candidate_archive, "latest.pt", "checkpoints/candidate.pt"),
                                          (args.baseline_archive or args.candidate_archive, "best.pt", "checkpoints/baseline.pt"),
                                          (args.candidate_archive, "transformer.json", "transformer.json"),
                                          (args.candidate_archive, "tokenizer.json", "tokenizer.json")):
        with ZipFile(archive_path) as archive, archive.open(member) as stream, (output / target).open("xb") as destination:
            shutil.copyfileobj(stream, destination)
    for role in ("candidate", "baseline"):
        if file_hash(output / f"checkpoints/{role}.pt") != report[role]["sha256"]:
            raise ValueError(f"Source archive changed during packaging: {role}")
    for part in ("validation", "assessment"):
        write_rows(output / f"evaluation/{part}.jsonl", data[part])
    write_rows(output / "evaluation/exposed-regression.jsonl", reading_cases())
    write_rows(output / "evaluation/real-validation.jsonl", real)
    write_json(output / "evaluation/real-screening.json", {"source_sha256": file_hash(real_path),
                                                           "included": len(real), "excluded": excluded})
    for name in ("documents.jsonl", "examples.jsonl"):
        shutil.copyfile(root / "datasets/v0.1.0/validation" / name, output / "dataset/validation" / name)
    shutil.copyfile(root / "scripts/run_ai05_kaggle.py", output / "RUN_KAGGLE_CELL.py")
    write_json(output / "ai05-manifest.json", {"run_type": "ai05_evaluation_v1", **report,
               "files_sha256": {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()}})
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(f"ONE INPUT ZIP: {output.with_suffix('.zip')}")
    print(f"REPLACE ONE EXISTING KAGGLE CELL WITH: {output / 'RUN_KAGGLE_CELL.py'}")
    print("Both checkpoints included. Evaluation only; no training. No second Kaggle input required.")


if __name__ == "__main__":
    main()
