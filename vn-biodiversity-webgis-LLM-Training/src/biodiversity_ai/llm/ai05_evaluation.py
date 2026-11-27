"""AI05: evaluate explicit frozen checkpoints; never select or train a model."""

import argparse
from collections import Counter
import gc
import json
import math
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.training_data import file_hash
from biodiversity_ai.llm.instruction_data import CITATION, read_jsonl

REVIEW_FIELDS = ("correct_entity", "correct_intent", "grounded", "complete",
                 "factual_correct", "citation_supported", "hallucinated",
                 "appropriate_abstention", "repeated")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def verify_bundle(root):
    manifest = json.loads((root / "ai05-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("run_type") != "ai05_evaluation_v1":
        raise ValueError("Not an AI05 evaluation bundle")
    files = manifest["files_sha256"]
    required = {"checkpoints/candidate.pt", "checkpoints/baseline.pt", "transformer.json",
                "tokenizer.json", "evaluation/validation.jsonl", "evaluation/assessment.jsonl",
                "evaluation/exposed-regression.jsonl", "evaluation/real-validation.jsonl"}
    if not required <= set(files):
        raise ValueError("Incomplete evaluation snapshot")
    for name, expected in files.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file() or file_hash(path) != expected:
            raise ValueError(f"Bundle hash mismatch: {name}")
    if manifest["candidate"]["archive_member"] != "latest.pt":
        raise ValueError("Candidate must explicitly be the newly trained latest.pt")
    for role in ("candidate", "baseline"):
        if manifest[role]["sha256"] != files[f"checkpoints/{role}.pt"]:
            raise ValueError(f"Checkpoint identity mismatch: {role}")
    return manifest


def synthetic_metrics(rows):
    from biodiversity_ai.llm.evidence_curriculum_data import summarize
    result = summarize(rows)
    answerable = [r for r in rows if not r["expected_refusal"]]
    refusals = [r for r in rows if r["expected_refusal"]]
    conversation = [r for r in answerable if r.get("history")]
    for name, subset in (("answerable", answerable), ("refusal", refusals), ("conversation", conversation)):
        passed = sum(r["score"]["task_pass"] for r in subset)
        result[name] = {"cases": len(subset), "passed": passed,
                        "rate": passed / len(subset) if subset else None}
    return result


def reviewed_metrics(rows):
    result = {}
    for field in REVIEW_FIELDS:
        values = [r.get("review", {}).get(field) for r in rows]
        if any(v is not None and type(v) is not bool for v in values):
            raise ValueError(f"Review labels must be boolean or null: {field}")
        known = [v for v in values if v is not None]
        result[field] = {"reviewed": len(known), "total": len(rows),
                         "rate": sum(known) / len(known) if known else None}
    return result


def evaluate(args):
    import torch
    from biodiversity_ai.llm.evidence_curriculum_data import score_answer
    from biodiversity_ai.llm.evidence_reading import score_reading_answer, summarize_reading
    from biodiversity_ai.llm.instruction_data import encode_example, PROMPT_VERSION, render_prompt
    from biodiversity_ai.llm.instruction_training import evaluate_loss, generate, load_model
    from biodiversity_ai.assistant.evaluation.transformer_retrieval import retrieve

    root = args.bundle.resolve()
    manifest = verify_bundle(root)
    if args.output.exists() or args.output.with_suffix(".zip").exists():
        raise FileExistsError(args.output)
    if args.max_new_tokens < 1 or args.batch_size < 1:
        raise ValueError("Positive generation budget and batch size required")
    device = torch.device(args.device)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU first")
    output = args.output
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    sets = {name: list(read_jsonl(root / f"evaluation/{name}.jsonl"))
            for name in ("validation", "assessment", "exposed-regression", "real-validation")}
    for name, rows in sets.items():
        if not rows or len({r["example_id"] for r in rows}) != len(rows):
            raise ValueError(f"Empty or duplicate evaluation IDs: {name}")
    context = json.loads((root / "transformer.json").read_text(encoding="utf-8"))["generator"]["context_length"]
    retrieve(root / "dataset", root / "evaluation/real-validation.jsonl", root / "tokenizer.json",
             output / "retrieval", partition="validation", context=context,
             answer_budget=args.max_new_tokens)
    # The existing retriever is entity/section + BM25, not embedding/pgvector Hybrid RAG.
    retrieved_path = output / "retrieval/retrieved-input.jsonl"
    retrieval_manifest = json.loads((output / "retrieval/manifest.json").read_text(encoding="utf-8"))
    if (retrieval_manifest["predictions_sha256"] != file_hash(retrieved_path)
            or retrieval_manifest.get("gold_used_for_selection") is not False):
        raise ValueError("Unverified retrieval snapshot")
    sets["real-retrieved"] = list(read_jsonl(retrieved_path))
    if [r["example_id"] for r in sets["real-retrieved"]] != [r["example_id"] for r in sets["real-validation"]]:
        raise ValueError("Retrieval changed evaluation question IDs or order")
    # Gold document IDs are used only here, after retrieval, to measure coverage.
    reference = {r["example_id"]: {e["document_id"] for e in r.get("evidence", [])}
                 for r in sets["real-validation"]}
    retrieval_scores = []
    for row in sets["real-retrieved"]:
        gold = reference[row["example_id"]]
        found = {e["document_id"] for e in row.get("evidence", [])}
        retrieval_scores.append({"example_id": row["example_id"], "reference_documents": len(gold),
                                 "matched_reference_documents": len(gold & found),
                                 "reference_recall": len(gold & found) / len(gold) if gold else None})
    write_rows(output / "retrieval-reference-coverage.jsonl", retrieval_scores)
    recalls = [r["reference_recall"] for r in retrieval_scores if r["reference_recall"] is not None]
    summary = {"run_type": "ai05_evaluation_v1", "training_executed": False,
               "status": "automatic_evaluation_complete_real_source_review_pending",
               "candidate": manifest["candidate"], "baseline": manifest["baseline"],
               "decoding": {"strategy": "greedy", "no_repeat_ngram_size": 0,
                            "repetition_penalty": 1.0, "max_new_tokens": args.max_new_tokens},
               "models": {}, "assessment_status": "previously_exposed_comparison_not_final_test",
               "final_test_used": False, "release_ready": False,
               "retrieval_reference_document_coverage": {"review_snapshot_queries": len(recalls),
                    "mean_reference_document_recall": sum(recalls) / len(recalls) if recalls else None,
                    "claim_span_recall_measured": False},
               "hybrid_rag": {"status": "pending", "current_run": "entity_section_bm25_v2",
                              "dense_pgvector_reranker_tested": False},
               "image_species_matching": "not_tested", "application_session_memory": "not_tested",
               "limitations": ["Synthetic task checks are not real-world factual accuracy.",
                               "Real-source factuality, groundedness, citations and hallucination require review.",
                               "Historical assessment was exposed; no independent final-test claim.",
                               "Answer-token perplexity is conditional SFT loss, not general-language perplexity.",
                               "Guard substitutions are diagnostics, never counted as model answers."]}
    for role in ("baseline", "candidate"):
        print(f"Loading {role}: {manifest[role]}", flush=True)
        model, tokenizer, checkpoint = load_model(root / f"checkpoints/{role}.pt", root / "transformer.json",
                                                  root / "tokenizer.json", device)
        if checkpoint["manifest"].get("prompt_version") not in (None, PROMPT_VERSION):
            raise ValueError("Checkpoint prompt version mismatch")
        if role == "candidate" and checkpoint["manifest"].get("revision") != "value_focus_v1":
            raise ValueError("Candidate is not the value-SFT checkpoint")
        checkpoint_step = checkpoint.get("step")
        if role == "candidate" and (not isinstance(checkpoint_step, int) or checkpoint_step < 1):
            raise ValueError("Candidate has no completed training steps")
        if role == "baseline" and manifest[role].get("preserved_step_zero") and checkpoint_step != 0:
            raise ValueError("Embedded baseline is not the preserved step-zero checkpoint")
        if (role == "candidate" or manifest[role].get("preserved_step_zero")) and (
                checkpoint["manifest"].get("parent_checkpoint_sha256") !=
                manifest["baseline"]["original_standard_checkpoint_sha256"]):
            raise ValueError("Checkpoint lineage does not match the standard curriculum")
        del checkpoint
        model.eval()
        model_report = {"checkpoint_sha256": manifest[role]["sha256"], "step": checkpoint_step, "sets": {}}
        for name, rows in sets.items():
            real = name.startswith("real-")
            encoded = [encode_example({**row, "approved_answer": row.get("approved_answer") or row["expected_answer"]},
                                      tokenizer, context) for row in rows] if name != "real-retrieved" else []
            usable = [r for r in encoded if r is not None]
            if name in ("validation", "assessment") and len(usable) != len(rows):
                raise ValueError(f"Frozen synthetic evaluation rows exceed model context: {name}")
            loss = evaluate_loss(model, usable, args.batch_size, tokenizer.token_to_id("<pad>"), device) if usable else None
            predictions, excluded = [], []
            prediction_path = output / f"{role}-{name}-predictions.jsonl"
            with prediction_path.open("x", encoding="utf-8") as stream:
                for index, row in enumerate(rows, 1):
                    if len(tokenizer.encode(render_prompt(row), add_special_tokens=False).ids) >= context:
                        excluded.append({"example_id": row["example_id"], "reason": "prompt_exceeds_context"})
                        continue
                    result = generate(model, tokenizer, row, args.max_new_tokens, 0, 1.0)
                    prediction = {**row, **result, "checkpoint_sha256": manifest[role]["sha256"],
                                  "model_role": role, "review": {f: None for f in REVIEW_FIELDS}}
                    if not real:
                        scorer = score_reading_answer if name == "exposed-regression" else score_answer
                        prediction["score"] = scorer(row, result["answer"])
                    predictions.append(prediction)
                    stream.write(json.dumps(prediction, ensure_ascii=False) + "\n")
                    stream.flush()
                    if index % 24 == 0 or index == len(rows):
                        print(f"{role}/{name}: {index}/{len(rows)}", flush=True)
            diagnostics = Counter()
            for row in predictions:
                citations = set(CITATION.findall(row["answer"]))
                valid = {str(e["number"]) for e in row.get("evidence", [])}
                diagnostics["invalid_citation_number"] += bool(citations - valid)
                for key in ("repetition_detected", "lexically_supported", "informative_answer"):
                    diagnostics[key] += bool(row.get(key))
                diagnostics["guard_intervened"] += bool(row.get("guard_reason"))
                diagnostics["context_limit"] += row["finish_reason"] == "context_limit"
            metrics = {"input_rows": len(rows), "generated_rows": len(predictions), "generation_excluded": excluded,
                       "conditional_answer_token_loss": loss,
                       "conditional_answer_token_perplexity": math.exp(loss) if loss is not None and loss < 700 else None,
                       "loss_rows": len(usable), "loss_excluded_rows": len(encoded) - len(usable),
                       "loss_not_applicable_after_retrieval": name == "real-retrieved",
                       "automatic_diagnostics_not_factuality": dict(diagnostics)}
            if real:
                metrics["human_review"] = reviewed_metrics(predictions)
            else:
                metrics["synthetic"] = (summarize_reading(predictions) if name == "exposed-regression"
                                         else synthetic_metrics(predictions))
            model_report["sets"][name] = metrics
            write_json(output / f"{role}-metrics.json", model_report)
        summary["models"][role] = model_report
        del model, tokenizer
        gc.collect()
        if device.type == "cuda":
            torch.cuda.empty_cache()
    summary["comparison"] = {}
    for name in ("validation", "assessment"):
        baseline = summary["models"]["baseline"]["sets"][name]["synthetic"]
        candidate = summary["models"]["candidate"]["sets"][name]["synthetic"]
        summary["comparison"][name] = {"task_pass_delta": candidate["passed"] - baseline["passed"],
                                       "pair_pass_delta": candidate["pairs_passed"] - baseline["pairs_passed"],
                                       "candidate_selected_automatically": False}
    write_json(output / "ai05-summary.json", summary)
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p)
                                          for p in output.rglob("*") if p.is_file()})
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps(summary["comparison"], ensure_ascii=False, indent=2), flush=True)
    print(f"AI05 artifacts: {output.with_suffix('.zip')}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--max-new-tokens", type=int, default=96)
    parser.add_argument("--batch-size", type=int, default=8)
    args = parser.parse_args()
    evaluate(args)


if __name__ == "__main__":
    main()
