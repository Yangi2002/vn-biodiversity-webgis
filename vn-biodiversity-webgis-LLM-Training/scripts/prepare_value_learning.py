"""Repackage the frozen value-standard inputs with the original prompt; no model run."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.ai05_evaluation import write_json, write_rows
from biodiversity_ai.llm.grounded_sources import source_response
from biodiversity_ai.llm.instruction_data import encode_example, read_jsonl
from biodiversity_ai.llm.source_context import input_view
from biodiversity_ai.llm.training_data import file_hash, records_hash
from biodiversity_ai.llm.value_standard_tuning import STANDARD_SHA256, VERSION
from biodiversity_ai.llm.value_standard_tuning import encode_training
from biodiversity_ai.llm.value_learning import probe_batch, reading_curriculum


def prepare(source, project, reference_archive=None):
    from tokenizers import Tokenizer
    source = source.resolve()
    original = json.loads((source / "value-standard-manifest.json").read_text(encoding="utf-8"))
    if original["version"] != "value-standard-tune-v2" or original["standard_sha256"] != STANDARD_SHA256:
        raise ValueError("Use the frozen v2 INPUT bundle, not a result or repair checkpoint")
    for name, digest in original["files_sha256"].items():
        path = (source / name).resolve()
        if not path.is_relative_to(source) or not path.is_file() or file_hash(path) != digest:
            raise ValueError(f"Changed frozen input: {name}")
    if file_hash(source / "checkpoint/standard.pt") != STANDARD_SHA256:
        raise ValueError("Wrong value-SFT baseline")
    tokenizer = Tokenizer.from_file(str(source / "tokenizer.json"))
    context = json.loads((source / "transformer.json").read_text(encoding="utf-8"))["generator"]["context_length"]
    data = {}
    for part, digest in original["records_sha256"].items():
        rows = list(read_jsonl(source / f"data/{part}.jsonl"))
        if records_hash(rows) != digest:
            raise ValueError(f"Changed frozen records: {part}")
        rebuilt = deepcopy(rows)
        for old, row in zip(rows, rebuilt):
            row.pop("prompt_policy", None)
            if "model_input" in row:
                row["model_input"].pop("prompt_policy", None)
            # Only the system prompt changes; never repack sources, history or labels.
            restored = deepcopy(row)
            if "prompt_policy" in old:
                restored["prompt_policy"] = old["prompt_policy"]
            if "model_input" in old and "prompt_policy" in old["model_input"]:
                restored["model_input"]["prompt_policy"] = old["model_input"]["prompt_policy"]
            if restored != old:
                raise ValueError("Unexpected change beyond system prompt")
            if encode_example({**input_view(row), "approved_answer": row["approved_answer"]}, tokenizer, context) is None:
                raise ValueError(f"Frozen row does not fit original prompt: {row['example_id']}")
            if part in ("train", "train_probe") and not row["expected_refusal"]:
                view = input_view(row)
                check = source_response(row["approved_answer"], view["evidence"], view["question"], view.get("history", []))
                if not check["accepted"]:
                    raise ValueError(f"Train gold rejected by delivery: {row['example_id']}: {check['reason']}")
        data[part] = rebuilt
    training = {r["example_id"]: r for r in data["train"]}
    for row in data["train_probe"]:
        if {k: v for k, v in row.items() if k != "diagnostic_origin"} != training[row["example_id"]]:
            raise ValueError("Probe must be an exact subset of training")
    original_partitions = {part: records_hash(rows) for part, rows in data.items()}
    data.update(reading_curriculum(data["train"], tokenizer, context, original["seed"]))
    negatives = [{k: deepcopy(v) for k, v in row.items() if k != "diagnostic_origin"}
                 for row in data["train_probe"] if row["expected_refusal"]]
    if len(negatives) != 8:
        raise ValueError("Preserve the eight original short TRAIN refusal examples")
    data["reading_direct"].extend(negatives)
    training = {r["example_id"]: r for r in data["train"]}
    for part in ("reading_copy", "reading_direct"):
        if any(row != training.get(row["example_id"]) for row in data[part]):
            raise ValueError("Curriculum changed a training question, context or target")
    encoded_probe = [encode_training(row, tokenizer, context) for row in data["train_probe"]]
    # Exercise the real encoder-to-sampler contract before creating an upload ZIP.
    for step in range(1, 65):
        probe_batch(encoded_probe, step, 8, original["seed"])
        for part in ("reading_copy", "reading_direct"):
            if step == 1:
                encoded_curriculum = [encode_training(row, tokenizer, context) for row in data[part]]
                probe_batch(encoded_curriculum, step, 8, original["seed"])
    bundle_id = "stac-bot-value-learning-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = project / "artifacts/kaggle" / bundle_id
    output.mkdir(parents=True, exist_ok=False)
    shutil.copytree(project / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("checkpoint/standard.pt", "tokenizer.json", "transformer.json"):
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    (output / "data").mkdir()
    for path in (source / "data").iterdir():
        if path.is_file() and path.stem not in data:
            shutil.copyfile(path, output / "data" / path.name)
    for part, rows in data.items():
        write_rows(output / f"data/{part}.jsonl", rows)
    reference = None
    if reference_archive is not None:
        with ZipFile(reference_archive) as archive:
            checks = json.loads(archive.read("checksums.json"))
            for name in ("tokenizer.json", "transformer.json"):
                if file_hash(source / name) != checks[name] or hashlib.sha256(archive.read(name)).hexdigest() != checks[name]:
                    raise ValueError("Reference tokenizer/config differs from standard")
            digest = "1c595d4213562b2263d7f3909961e9be047827950c82a1ce677cda34ca14559f"
            if checks["latest.pt"] != digest:
                raise ValueError("Expected the reviewed v3.1 step-64 candidate")
            target = output / "checkpoint/reference-v3.1.pt"
            with archive.open("latest.pt") as stream, target.open("xb") as destination:
                shutil.copyfileobj(stream, destination)
            if file_hash(target) != digest:
                raise ValueError("Reference weights changed")
            reference = {"name": "v3.1-step64", "path": "checkpoint/reference-v3.1.pt", "sha256": digest}
    report = {**original, "version": VERSION, "bundle_id": bundle_id,
        "source_input_manifest_sha256": file_hash(source / "value-standard-manifest.json"),
        "source_records_sha256": original["records_sha256"],
        "records_sha256": {p: records_hash(rows) for p, rows in data.items()},
        "new_prompt_policy": None, "only_input_change": "original_prompt_plus_train_only_curriculum_subsets",
        "preserved_v3_partitions_sha256": original_partitions,
        "cases": {part: len(rows) for part, rows in data.items()}, "comparison_reference": reference,
        "budget": {**original["budget"], "warmup_learning_rate": 5e-5,
                   "warmup_steps": 192, "curriculum_stage_steps": 64, "evaluate_every": 64,
                   "warmup_objective": "weighted_ce_with_generated_repeat"},
        "training_executed": False, "release_ready": False,
        "encoder_sampler_audit": {"passed": True, "real_probe_rows": len(encoded_probe),
                                  "steps_checked": 64, "model_loaded": False},
        "purpose": "Repair source-name resolution and test answer learning without prompt drift or auxiliary losses"}
    report.pop("files_sha256")
    freeze = json.loads((source / "comparison-freeze.json").read_text(encoding="utf-8"))
    freeze.update(partitions=report["records_sha256"], prompt_policy=None,
                  original_prompt_control="identical_to_candidate_prompt_no_duplicate_run",
                  source_input_manifest_sha256=report["source_input_manifest_sha256"],
                  source_records_sha256=report["source_records_sha256"],
                  scoring_code_sha256={p.name: file_hash(p) for p in (output / "src/biodiversity_ai/llm").glob("*.py")},
                  comparison_reference=reference, preserved_v3_partitions_sha256=original_partitions,
                  warmup={"objective": "weighted_ce_with_generated_repeat", "learning_rate": 5e-5,
                          "steps": 192, "stage_steps": 64, "full_pass_before_repeat": True,
                          "phases": ["reading_copy", "reading_direct", "train_probe"],
                          "replay": False, "kl": False, "contrastive": False, "repetition_loss": True})
    write_json(output / "comparison-freeze.json", freeze)
    cell = (project / "scripts/run_value_standard_kaggle.py").read_text(encoding="utf-8")
    if f'"{VERSION}"' not in cell:
        raise ValueError("Cell version differs from runtime")
    (output / "RUN_KAGGLE_CELL.py").write_text(cell.replace("BUNDLE_ID = None", f"BUNDLE_ID = {bundle_id!r}"), encoding="utf-8")
    report["files_sha256"] = {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()}
    write_json(output / "value-standard-manifest.json", report)
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps({"bundle": str(output), "zip": str(output.with_suffix('.zip')),
                      "cell": str(output / "RUN_KAGGLE_CELL.py"), "standard_sha256": STANDARD_SHA256,
                      "cases": {p: len(rows) for p, rows in data.items()}, "training_executed": False}, ensure_ascii=True))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-bundle", type=Path, required=True)
    parser.add_argument("--reference-archive", type=Path)
    args = parser.parse_args()
    prepare(args.frozen_bundle, Path(__file__).resolve().parents[1], args.reference_archive)
