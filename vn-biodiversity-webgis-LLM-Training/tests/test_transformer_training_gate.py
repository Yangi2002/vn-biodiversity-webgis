import json

import pytest

from biodiversity_ai.llm.training_data import load_approved_corpus


def test_audit_only_corpus_cannot_train(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "audit-report.json").write_text(
        json.dumps({"status": "audit_only_export_blocked"}), encoding="utf-8"
    )
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({"approved_for_training": True}), encoding="utf-8")
    with pytest.raises(ValueError, match="not been exported"):
        load_approved_corpus(corpus, approval)


def test_exported_corpus_still_needs_review(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "audit-report.json").write_text(
        json.dumps({"status": "exported_pending_manual_quality_review",
                    "cross_partition_leakage": [], "output_sha256": {}}), encoding="utf-8"
    )
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({"approved_for_training": False}), encoding="utf-8")
    with pytest.raises(ValueError, match="approval"):
        load_approved_corpus(corpus, approval)
