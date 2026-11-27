"""Export real BM25 evidence for native Transformer evaluation, without gold selection."""

import argparse
import json
import hashlib
import re
from pathlib import Path

from tokenizers import Tokenizer

from biodiversity_ai.assistant.contracts import DatasetPartition
from biodiversity_ai.assistant.corpus.dataset_io import load_dataset_slice
from biodiversity_ai.assistant.retrieval.bm25 import Bm25Retriever
from biodiversity_ai.llm.instruction_data import NOISE, read_jsonl, render_prompt
from biodiversity_ai.llm.training_data import file_hash
from biodiversity_ai.llm.evidence_policy import question_section, resolve_from_names


def retrieve(dataset, input_path, tokenizer_path, output, partition="validation",
             context=512, answer_budget=128, limit=5, candidate_limit=20):
    if output.exists():
        raise FileExistsError(output)
    if not 0 < answer_budget < context or not 0 < limit <= candidate_limit:
        raise ValueError("Invalid retrieval/context budget")
    rows = list(read_jsonl(input_path))
    if not rows or any(r.get("partition") != partition for r in rows):
        raise ValueError("Empty input or wrong evaluation partition")
    documents = load_dataset_slice(dataset, DatasetPartition(partition)).documents
    catalog = set()
    for doc in documents:
        catalog.add((doc.title.rsplit(" - ", 1)[0], doc.entity_id))
        first = doc.content.split("\n", 1)[0]
        if "(" in first and ")" in first:
            scientific = first.split("(", 1)[1].split(")", 1)[0]
            if re.fullmatch(r"[A-Z][a-z]+ [a-z][a-z-]+(?: [a-z][a-z-]+)?", scientific):
                catalog.add((scientific, doc.entity_id))
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    output.mkdir(parents=True)
    predictions = output / "retrieved-input.jsonl"
    with predictions.open("x", encoding="utf-8") as stream:
        for row in rows:
            query = row["question"]
            resolved = resolve_from_names(query, row.get("history", []), catalog)
            section = question_section(query)
            # Selection sees no gold labels, entity IDs, references, or approved answers.
            candidates = [d for d in documents if len(resolved) == 1
                          and d.entity_id == resolved[0] and section and d.section == section]
            hits = Bm25Retriever(candidates).search(query, limit=candidate_limit)
            current = {**row, "evidence": []}
            rejected = []
            for hit in hits:
                doc = hit.document
                if NOISE.search(doc.content):
                    rejected.append({"document_id": doc.document_id, "reason": "noise_requires_review"})
                    continue
                evidence = {"number": len(current["evidence"]) + 1, "document_id": doc.document_id,
                            "entity_id": doc.entity_id, "title": doc.title, "content": doc.content,
                            "source_name": doc.source_name, "source_url": doc.source_url,
                            "retrieval_score": hit.score}
                attempt = {**current, "evidence": [*current["evidence"], evidence]}
                if len(tokenizer.encode(render_prompt(attempt), add_special_tokens=False).ids) + answer_budget > context:
                    # Keep an exact prefix of the source, with recorded character span.
                    original = evidence["content"]
                    low, high = 0, len(original)
                    while low < high:
                        middle = (low + high + 1) // 2
                        evidence["content"] = original[:middle]
                        trial = {**current, "evidence": [*current["evidence"], evidence]}
                        fits = len(tokenizer.encode(render_prompt(trial), add_special_tokens=False).ids) + answer_budget <= context
                        if fits:
                            low = middle
                        else:
                            high = middle - 1
                    evidence["content"] = original[:low]
                    if low < 40:
                        rejected.append({"document_id": doc.document_id, "reason": "context_budget"})
                        continue
                    evidence["source_char_span"] = [0, low]
                    evidence["source_content_sha256"] = hashlib.sha256(original.encode("utf-8")).hexdigest()
                    evidence["truncated"] = True
                    attempt = {**current, "evidence": [*current["evidence"], evidence]}
                current = attempt
                if len(current["evidence"]) == limit:
                    break
            # Old tokenized oracle prompts must never be mistaken for retrieved inputs.
            current.pop("input_ids", None)
            current.pop("labels", None)
            current["reference_evidence"] = row.get("evidence", [])
            current["reference_answer"] = row.get("approved_answer")
            current["reference_should_abstain"] = row.get("should_abstain")
            # Changing evidence invalidates answer/refusal/citation labels. Never score them as gold.
            current["approved_answer"] = None
            current["should_abstain"] = None
            current["evaluation_reference_status"] = "requires_review_after_retrieval"
            current["retrieval"] = {"strategy": "entity_section_bm25_v2", "query": query,
                                    "resolved_entities": resolved, "section": section,
                                    "resolution_status": "resolved" if len(resolved) == 1 else "ambiguous_or_unknown",
                                    "rejected": rejected, "gold_used_for_selection": False}
            stream.write(json.dumps(current, ensure_ascii=False) + "\n")
    report = {"strategy": "entity_section_bm25_v2", "partition": partition,
              "retrieval_code_sha256": file_hash(Path(__file__)),
              "evaluation_labels": "invalidated_requires_review",
              "input_sha256": file_hash(input_path), "predictions_sha256": file_hash(predictions),
              "documents_sha256": file_hash(dataset / partition / "documents.jsonl"),
              "tokenizer_sha256": file_hash(tokenizer_path), "context_length": context,
              "answer_budget": answer_budget, "gold_used_for_selection": False,
              "limitations": ["Exact name/section constrained BM25; not a dense/hybrid benchmark.",
                              "Unknown/ambiguous names or unsupported intents produce empty evidence.",
                              "Prefix snippets may omit relevant claims; scientific verification remains manual.",
                              "History is supplied context, not a backend memory integration test.",
                              "Original reference citations are diagnostic metadata, not retrieved gold labels."]}
    (output / "manifest.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-directory", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--partition", choices=("validation", "test"), default="validation")
    parser.add_argument("--final-test", action="store_true")
    parser.add_argument("--context-length", type=int, default=512)
    parser.add_argument("--answer-budget", type=int, default=128)
    args = parser.parse_args()
    if args.partition == "test" and not args.final_test:
        parser.error("Opening test requires --final-test")
    print(json.dumps(retrieve(args.dataset_directory, args.input, args.tokenizer,
                              args.output_directory, args.partition,
                              args.context_length, args.answer_budget), indent=2))


if __name__ == "__main__":
    main()
