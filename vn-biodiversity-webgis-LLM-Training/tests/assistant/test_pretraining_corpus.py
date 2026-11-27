import json

import pytest

from biodiversity_ai.assistant.corpus.prepare_pretraining import PARTITIONS, digest, prepare


def fixture_data(root, shared=False):
    for part in PARTITIONS:
        folder = root / part
        folder.mkdir(parents=True)
        row = {"document_id": part, "entity_id": "shared" if shared else part,
               "content": (part + " approved narrative text ") * 10,
               "source_name": "fixture", "section": "description"}
        (folder / "documents.jsonl").write_text(json.dumps(row), encoding="utf-8")


def test_audit_does_not_export_unapproved_text(tmp_path):
    fixture_data(tmp_path / "input")
    result = prepare(tmp_path / "input", tmp_path / "output")
    assert result["status"] == "audit_only_export_blocked"
    assert result["token_count"] is None
    assert not (tmp_path / "output/train/pretraining.jsonl").exists()


def test_cross_partition_entities_block_export(tmp_path):
    fixture_data(tmp_path / "input", shared=True)
    result = prepare(tmp_path / "input", tmp_path / "output")
    assert result["cross_partition_leakage"][0]["kind"] == "entity"


def test_approved_export_and_no_overwrite(tmp_path):
    fixture_data(tmp_path / "input")
    approvals = []
    for part in PARTITIONS:
        text = ((part + " approved narrative text ") * 10).strip()
        approvals.append({"document_id": part, "content_sha256": digest(text),
                          "approved_for_pretraining": True, "reviewer": "fixture",
                          "rights_evidence": "Self-authored test text"})
    path = tmp_path / "approvals.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in approvals), encoding="utf-8")
    result = prepare(tmp_path / "input", tmp_path / "output", path)
    assert result["status"] == "exported_pending_manual_quality_review"
    assert (tmp_path / "output/train/pretraining.jsonl").exists()
    with pytest.raises(FileExistsError):
        prepare(tmp_path / "input", tmp_path / "output", path)
