import json

from biodiversity_ai.assistant.evaluation.score_native_transformer import score


def test_missing_review_is_not_counted_as_correct_or_wrong(tmp_path):
    path = tmp_path / "review.jsonl"
    path.write_text(json.dumps({"example_id": "a", "checkpoint_sha256": "fixture",
                                "review": {"grounded": True}}) + "\n", encoding="utf-8")
    report = score(path)
    assert report["status"] == "awaiting_factuality_review"
    assert report["criteria"]["grounded"]["rate"] == 1.0
    assert report["criteria"]["factual_correct"]["rate"] is None
    assert report["release_ready"] is False
