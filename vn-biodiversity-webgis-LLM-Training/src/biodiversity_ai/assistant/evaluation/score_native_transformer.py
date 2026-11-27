"""Aggregate explicit factuality reviews, without inventing missing human labels."""

import argparse
import json
from pathlib import Path

from biodiversity_ai.llm.instruction_data import read_jsonl
from biodiversity_ai.llm.training_data import file_hash


CRITERIA = ("correct_entity", "correct_intent", "factual_correct", "grounded",
            "citation_supported", "complete", "appropriate_abstention", "hallucinated", "repeated")


def score(path):
    rows = list(read_jsonl(path))
    if not rows or len({r["example_id"] for r in rows}) != len(rows):
        raise ValueError("Expected nonempty unique reviewed predictions")
    checkpoints = {r.get("checkpoint_sha256") for r in rows}
    if len(checkpoints) != 1 or None in checkpoints:
        raise ValueError("One checkpoint identity required per review file")
    metrics = {}
    for criterion in CRITERIA:
        values = [r.get("review", {}).get(criterion) for r in rows]
        if any(value is not None and type(value) is not bool for value in values):
            raise ValueError(f"Use true/false/null for {criterion}, not numeric guesses")
        reviewed = [v for v in values if v is not None]
        metrics[criterion] = {"reviewed": len(reviewed), "true": sum(reviewed),
                              "rate": sum(reviewed) / len(reviewed) if reviewed else None}
    complete = all(m["reviewed"] == len(rows) for m in metrics.values())
    return {"status": "factuality_review_complete" if complete else "awaiting_factuality_review",
            "examples": len(rows), "checkpoint_sha256": next(iter(checkpoints)),
            "reviewed_predictions_sha256": file_hash(path), "criteria": metrics,
            "release_ready": False,
            "limitations": ["Rates describe supplied reviewer labels, not an automated truth oracle.",
                             "hallucinated/repeated true rates are errors, not quality scores.",
                             "Model selection and release acceptance require a documented decision."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed-predictions", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = score(args.reviewed_predictions)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
