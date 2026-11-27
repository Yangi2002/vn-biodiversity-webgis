"""CPU-only data/retrieval regression against a preserved research ZIP."""

import argparse
import json
from pathlib import Path
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.assistant.evaluation.transformer_retrieval import retrieve
from biodiversity_ai.llm.instruction_data import prepare, read_jsonl
from biodiversity_ai.llm.training_data import file_hash


def retrieval_counts(rows, provided):
    references = {r["example_id"]: r for r in provided}
    positive = [r for r in rows if not references[r["example_id"]].get("should_abstain")]
    def target(row):
        return references[row["example_id"]]["entity_ids"]
    return {"positive_cases": len(positive),
            "any_original_reference_doc": sum(bool(
                {e["document_id"] for e in references[r["example_id"]]["evidence"]}
                & {e["document_id"] for e in r["evidence"]}) for r in positive),
            "any_target_entity": sum(any(e.get("entity_id") in target(r) for e in r["evidence"]) for r in positive),
            "top1_target_entity": sum(bool(r["evidence"]) and r["evidence"][0].get("entity_id") in target(r) for r in positive),
            "empty_evidence": sum(not r["evidence"] for r in rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    args.output.mkdir(parents=True, exist_ok=False)
    with ZipFile(args.research_archive) as archive:
        for name in ("sft-data/validation.jsonl", "retrieval/retrieved-input.jsonl"):
            destination = args.output / "original" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(name))
    source = args.output / "original/sft-data/validation.jsonl"
    print("Running constrained retrieval on unchanged development queries...", flush=True)
    retrieve(root / "datasets/v0.1.0", source,
             root / "artifacts/pretraining/tokenizer-v1/tokenizer.json", args.output / "retrieval-v2")
    print("Checking grounded SFT preparation...", flush=True)
    sft = prepare(root / "artifacts/sft/v0.1.0/train-v2-curated-review-v2.jsonl",
                  root / "artifacts/sft/v0.1.0/validation-v2-review.jsonl",
                  root / "artifacts/pretraining/tokenizer-v1/tokenizer.json",
                  args.output / "sft-v2", grounded_only=True)
    provided = list(read_jsonl(source))
    before = list(read_jsonl(args.output / "original/retrieval/retrieved-input.jsonl"))
    after = list(read_jsonl(args.output / "retrieval-v2/retrieved-input.jsonl"))
    report = {"original_archive": str(args.research_archive), "training_executed": False,
              "retrieval_before": retrieval_counts(before, provided),
              "retrieval_after": retrieval_counts(after, provided),
              "retrieved_labels_invalidated": all(r["approved_answer"] is None and r["should_abstain"] is None for r in after),
              "validation_byte_identical": file_hash(source) == file_hash(args.output / "sft-v2/validation.jsonl"),
              "validation_semantically_identical": list(read_jsonl(source)) == list(read_jsonl(args.output / "sft-v2/validation.jsonl")),
              "sft_policy": sft["training_policy"], "sft_counts": sft["counts"],
              "limitations": ["Development-set diagnostics; not final-test accuracy.",
                              "No checkpoint regeneration or quality improvement is established by CPU checks."]}
    (args.output / "review-summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
