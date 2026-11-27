import pytest

from biodiversity_ai.assistant.corpus.source_review import source_templates, expand_source_review


def document():
    return ("train", {"document_id": "a", "source_name": "source",
                      "source_url": "https://example.org/a", "metadata": {}}, "text", "hash")


def test_group_is_not_approved_by_default():
    rows = [document()]
    template = source_templates(rows)
    assert template[0]["approved_for_pretraining"] is False
    assert expand_source_review(rows, template) == {}


def test_review_is_bound_to_snapshot():
    rows = [document()]
    template = source_templates(rows)
    template[0].update(approved_for_pretraining=True, reviewer="owner", rights_evidence="written permission")
    assert expand_source_review(rows, template)["a"]["approved_for_pretraining"] is True
    template[0]["members_sha256"] = "stale"
    with pytest.raises(ValueError, match="snapshot"):
        expand_source_review(rows, template)


def test_approval_requires_evidence():
    rows = [document()]
    template = source_templates(rows)
    template[0]["approved_for_pretraining"] = True
    with pytest.raises(ValueError, match="evidence"):
        expand_source_review(rows, template)
