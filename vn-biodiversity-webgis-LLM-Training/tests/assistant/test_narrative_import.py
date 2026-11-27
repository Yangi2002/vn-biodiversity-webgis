import json

import pytest

from biodiversity_ai.assistant.ingestion.import_narrative import import_narrative


def setup_input(tmp_path):
    base = tmp_path / "base"
    for part in ("train", "validation", "test"):
        (base / part).mkdir(parents=True)
        rows = [{"document_id": "original", "entity_id": "species:A"}] if part == "validation" else []
        (base / part / "documents.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    row = {"document_id": "new", "entity_id": "species:A", "source_name": "owner",
           "source_url": "https://example.test/a", "text": "Reviewed narrative sentence. " * 5,
           "reviewer": "owner", "rights_evidence": "Owner permission",
           "content_kind": "narrative", "approved_for_pretraining": True}
    path = tmp_path / "input.jsonl"
    return base, row, path


def test_new_text_keeps_existing_entity_partition(tmp_path):
    base, row, path = setup_input(tmp_path)
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    report = import_narrative(path, base, tmp_path / "output")
    assert report["counts"] == {"train": 0, "validation": 1, "test": 0}


def test_occurrence_metadata_is_not_narrative_pretraining(tmp_path):
    base, row, path = setup_input(tmp_path)
    row["content_kind"] = "occurrence"
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="narrative"):
        import_narrative(path, base, tmp_path / "output")


def test_import_cannot_move_validation_entity_to_train(tmp_path):
    base, row, path = setup_input(tmp_path)
    row["partition"] = "train"
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="move"):
        import_narrative(path, base, tmp_path / "output")
