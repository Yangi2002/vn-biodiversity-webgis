"""Checks against evaluating the wrong checkpoint or inventing factuality labels."""

import hashlib
import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from biodiversity_ai.llm.ai05_evaluation import reviewed_metrics, synthetic_metrics, verify_bundle
from biodiversity_ai.llm.evidence_curriculum_data import make_partition, score_answer, validate_partitions


def builder():
    path = Path(__file__).resolve().parents[1] / "scripts/prepare_ai05_evaluation.py"
    spec = importlib.util.spec_from_file_location("prepare_ai05_for_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def value_archive(path, *, selected_baseline=True, corrupt_latest=False, changed_split=False):
    data = {part: make_partition(part, 2) for part in ("train", "validation", "assessment")}
    audit = validate_partitions(data)
    if changed_split:
        audit["partitions"]["assessment"]["records_sha256"] = "changed"
    files = {"best.pt": b"preserved standard weights", "latest.pt": b"new candidate weights",
             "transformer.json": b"{}", "tokenizer.json": b"{}"}
    summary = {"variant": "value_focus_v1", "baseline_selected": selected_baseline,
               "best_step": 0 if selected_baseline else 200,
               "candidate_sha256": hashlib.sha256(files["best.pt"]).hexdigest(),
               "parent_checkpoint_sha256": "original-standard-sha"}
    manifest = {"run_type": "evidence_value_sft_v1", "baseline_data_audit": audit, "seed": 3407}
    files["curriculum-revision-summary.json"] = json.dumps(summary).encode()
    files["input-manifest.json"] = json.dumps(manifest).encode()
    checksums = {name: hashlib.sha256(value).hexdigest() for name, value in files.items()}
    if corrupt_latest:
        files["latest.pt"] += b"tampered"
    with ZipFile(path, "x") as archive:
        for name, value in files.items():
            archive.writestr(name, value)
        archive.writestr("checksums.json", json.dumps(checksums))
    return checksums


def test_one_archive_uses_latest_as_candidate_and_step_zero_best_as_baseline(tmp_path):
    path = tmp_path / "value.zip"
    checksums = value_archive(path)
    report, data = builder().review_archives(path)
    assert report["candidate"]["archive_member"] == "latest.pt"
    assert report["candidate"]["sha256"] == checksums["latest.pt"]
    assert report["baseline"]["sha256"] == checksums["best.pt"]
    assert report["baseline"]["preserved_step_zero"] is True
    assert len(data["assessment"]) == 48
    assert report["assessment_previously_exposed"] is True


@pytest.mark.parametrize("options,error", [({"selected_baseline": False}, "no longer"),
    ({"corrupt_latest": True}, "checksum"), ({"changed_split": True}, "Frozen curriculum")])
def test_rejects_selected_new_best_corrupt_checkpoint_and_changed_frozen_split(tmp_path, options, error):
    path = tmp_path / "value.zip"
    value_archive(path, **options)
    with pytest.raises(ValueError, match=error):
        builder().review_archives(path)


def test_review_missing_values_remain_unknown_and_numeric_guesses_are_rejected():
    assert reviewed_metrics([{"review": {}}])["factual_correct"]["rate"] is None
    assert reviewed_metrics([{"review": {"hallucinated": False}}, {"review": {}}])["hallucinated"] == {
        "reviewed": 1, "total": 2, "rate": 0.0}
    with pytest.raises(ValueError, match="boolean or null"):
        reviewed_metrics([{"review": {"grounded": 1}}])


def test_guarded_refusal_never_replaces_raw_wrong_model_answer_in_task_score():
    row = next(r for r in make_partition("validation", 2) if r["expected_refusal"])
    prediction = {**row, "answer": "Một câu bịa. [1]", "guarded_answer": row["expected_answer"]}
    prediction["score"] = score_answer(row, prediction["answer"])
    metrics = synthetic_metrics([prediction])
    assert metrics["passed"] == 0
    assert metrics["refusal"]["passed"] == 0
    assert metrics["answerable"]["rate"] is None
    assert metrics["real_world_factuality_measured"] is False


def test_swapped_evidence_pair_requires_both_answers_to_pass():
    rows = make_partition("validation", 2)
    pair_id = next(r["pair_id"] for r in rows if r.get("pair_id"))
    pair = [r for r in rows if r.get("pair_id") == pair_id]
    predictions = [{**r, "score": score_answer(r, pair[0]["expected_answer"])} for r in pair]
    assert synthetic_metrics(predictions)["pairs_passed"] == 0


def test_bundle_rejects_changed_checkpoint_and_manifest_identity(tmp_path):
    names = ("checkpoints/candidate.pt", "checkpoints/baseline.pt", "transformer.json", "tokenizer.json",
             "evaluation/validation.jsonl", "evaluation/assessment.jsonl",
             "evaluation/exposed-regression.jsonl", "evaluation/real-validation.jsonl")
    hashes = {}
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
        hashes[name] = hashlib.sha256(name.encode()).hexdigest()
    manifest = {"run_type": "ai05_evaluation_v1", "files_sha256": hashes,
                "candidate": {"archive_member": "latest.pt", "sha256": hashes["checkpoints/candidate.pt"]},
                "baseline": {"sha256": hashes["checkpoints/baseline.pt"]}}
    marker = tmp_path / "ai05-manifest.json"
    marker.write_text(json.dumps(manifest), encoding="utf-8")
    assert verify_bundle(tmp_path)["candidate"]["archive_member"] == "latest.pt"
    manifest["candidate"]["archive_member"] = "best.pt"
    marker.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="latest.pt"):
        verify_bundle(tmp_path)
    manifest["candidate"]["archive_member"] = "latest.pt"
    marker.write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "checkpoints/candidate.pt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_bundle(tmp_path)
