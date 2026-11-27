"""Recheck frozen predictions and optionally run a CPU evidence-reading diagnostic.

Never trains, rewrites original outputs, or counts deterministic guard refusals
as model answers. All output goes into a new directory.
"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.evidence_policy import GUARD_VERSION, output_diagnostics
from biodiversity_ai.llm.evidence_reading import (
    READING_VERSION, guard_challenges, reading_cases, score_reading_answer, summarize_reading,
)
from biodiversity_ai.llm.training_data import file_hash


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def check_controls():
    results = []
    for item in guard_challenges():
        case = item["case"]
        diagnostic = output_diagnostics(item["answer"], case["evidence"], case["question"], case["history"])
        results.append({"case_id": case["example_id"], "answer": item["answer"],
                        "expected_allow": item["allow"], "actual_allow": diagnostic["guard_reason"] is None,
                        "passed": (diagnostic["guard_reason"] is None) == item["allow"], **diagnostic})
    return results


def rescore_archive(archive, output):
    summaries = {}
    checksums = json.loads(archive.read("checksums.json"))
    for name in archive.namelist():
        if not name.endswith("-predictions.jsonl"):
            continue
        raw = archive.read(name)
        if hashlib.sha256(raw).hexdigest() != checksums.get(name):
            raise ValueError(f"Original prediction hash mismatch: {name}")
        originals = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        rows, newly_blocked = [], []
        for row in originals:
            diagnostic = output_diagnostics(row["answer"], row["evidence"], row["question"], row.get("history", []))
            # Original answer, review labels, and old guard fields stay unchanged.
            rows.append({**row, "posthoc_guard_v3": diagnostic})
            if row.get("guard_reason") is None and diagnostic["guard_reason"]:
                newly_blocked.append({"example_id": row["example_id"], "answer": row["answer"],
                                      "reason": diagnostic["guard_reason"]})
        destination = output / "rescored" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_rows(destination, rows)
        summaries[name] = {"rows": len(rows), "source_predictions_sha256": checksums[name],
                           "old_guard_allowed": sum(r.get("guard_reason") is None for r in originals),
                           "new_guard_allowed": sum(r["posthoc_guard_v3"]["guard_reason"] is None for r in rows),
                           "new_guard_reasons": dict(Counter(r["posthoc_guard_v3"]["guard_reason"] or "allowed" for r in rows)),
                           "newly_blocked": newly_blocked, "raw_answers_changed": False}
    return summaries


def run_reading(archive, output, device, threads, max_new_tokens):
    import torch
    from biodiversity_ai.llm.instruction_training import generate, load_model
    torch.set_num_threads(threads)
    checksums = json.loads(archive.read("checksums.json"))
    inputs = output / "inference-inputs"
    for name in ("sft/best.pt", "transformer.json", "tokenizer.json"):
        target = inputs / name
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with archive.open(name) as source, target.open("wb") as destination:
            for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
                digest.update(block)
                destination.write(block)
        if digest.hexdigest() != checksums.get(name):
            raise ValueError(f"Original inference input hash mismatch: {name}")
    model, tokenizer, checkpoint = load_model(inputs / "sft/best.pt", inputs / "transformer.json",
                                             inputs / "tokenizer.json", torch.device(device))
    model.eval()
    checkpoint_sha = file_hash(inputs / "sft/best.pt")
    del checkpoint
    report = {"checkpoint_sha256": checkpoint_sha, "device": device,
              "torch": str(torch.__version__), "fixture_version": READING_VERSION,
              "max_new_tokens": max_new_tokens, "training_executed": False, "decoding": {}}
    for decoding, ngram, penalty in [("raw", 0, 1), ("controlled", 4, 1.1)]:
        rows = []
        for index, case in enumerate(reading_cases(), 1):
            prediction = generate(model, tokenizer, case, max_new_tokens, ngram, penalty)
            rows.append({**case, **prediction, "score": score_reading_answer(case, prediction["answer"]),
                         "checkpoint_sha256": checkpoint_sha})
            print(f"Reading {decoding}: {index}/{len(reading_cases())}", flush=True)
        write_rows(output / f"reading-{decoding}-predictions.jsonl", rows)
        report["decoding"][decoding] = summarize_reading(rows)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run-reading", action="store_true", help="Model inference only; never training")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--max-new-tokens", type=int, default=64)
    args = parser.parse_args()
    if args.threads < 1 or args.max_new_tokens < 1:
        parser.error("Positive thread/token counts required")
    if args.output.resolve() == args.research_archive.resolve() or args.output.exists():
        raise ValueError("Use a new output directory; preserve the original research archive")
    args.output.mkdir(parents=True, exist_ok=False)
    controls = check_controls()
    write_rows(args.output / "guard-controls.jsonl", controls)
    write_rows(args.output / "reading-cases.jsonl", reading_cases())
    summary = {"guard_version": GUARD_VERSION, "training_executed": False,
               "original_archive_sha256": file_hash(args.research_archive),
               "guard_controls": {"cases": len(controls), "passed": sum(r["passed"] for r in controls),
                                  "all_refuse_is_not_a_pass": True},
               "limitations": ["Posthoc guard changes do not improve the checkpoint's raw answers.",
                               "Synthetic reading probes are development diagnostics, not final-test accuracy.",
                               "Lexical support and informative text do not prove completeness or scientific correctness.",
                               "Conservative checks can reject valid paraphrases."]}
    if not all(r["passed"] for r in controls):
        write_json(args.output / "review-summary.json", summary)
        raise ValueError("Guard failed positive/negative controls; do not proceed to model inference")
    with ZipFile(args.research_archive) as archive:
        summary["frozen_predictions"] = rescore_archive(archive, args.output)
        if args.run_reading:
            summary["reading_model"] = run_reading(archive, args.output, args.device, args.threads, args.max_new_tokens)
    summary["recommendation"] = "hold_training_until_reading_behavior_is_established"
    write_json(args.output / "review-summary.json", summary)
    # Reports only: don't duplicate the preserved 200 MB checkpoint in this ZIP.
    report_archive = args.output.with_suffix(".zip")
    if report_archive.exists():
        raise FileExistsError(report_archive)
    from zipfile import ZIP_DEFLATED
    inputs = args.output / "inference-inputs"
    with ZipFile(report_archive, "x", compression=ZIP_DEFLATED) as destination:
        for path in args.output.rglob("*"):
            if path.is_file() and not path.is_relative_to(inputs):
                destination.write(path, path.relative_to(args.output).as_posix())
    print(json.dumps({"report": str(args.output / "review-summary.json"),
                      "report_zip": str(report_archive), "guard_controls": summary["guard_controls"],
                      "reading_model": summary.get("reading_model")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
