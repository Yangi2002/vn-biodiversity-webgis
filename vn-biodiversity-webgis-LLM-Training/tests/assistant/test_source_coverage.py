import json

from biodiversity_ai.assistant.corpus.source_coverage import coverage


def test_source_input_is_not_mistaken_for_export_or_verified_ingestion(tmp_path):
    dataset, corpus = tmp_path / "dataset", tmp_path / "corpus"
    for part in ("train", "validation", "test"):
        (dataset / part).mkdir(parents=True)
        (corpus / part).mkdir(parents=True)
        (dataset / part / "documents.jsonl").write_text(
            json.dumps({"source_name": "Europe PMC"}) + "\n", encoding="utf-8")
        (corpus / part / "pretraining.jsonl").write_text("", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"narrative_candidates": [{
        "name": "Europe PMC", "ingested": True,
    }]}), encoding="utf-8")
    report = coverage(dataset, corpus, registry, tmp_path)
    counts = report["by_partition_and_source"]["train"]["Europe PMC"]
    assert counts["input_documents"] == 1
    assert counts["exported_documents"] == 0
    assert report["registry_sources"][0]["ingestion_verified"] is False
