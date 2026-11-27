"""Create a clean immutable corpus by excluding audited noisy documents."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from biodiversity_ai.assistant.corpus.prepare_pretraining import PARTITIONS, write_jsonl


def filter_corpus(corpus: Path, quality: Path, output: Path):
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite: {output}")
    audit = json.loads((corpus / "audit-report.json").read_text(encoding="utf-8"))
    flags = [json.loads(line) for line in (quality / "flagged-documents.jsonl").read_text(
        encoding="utf-8").splitlines() if line.strip()]
    if any(set(flag["reasons"]) != {"page_boilerplate"} for flag in flags):
        raise ValueError("Only page-boilerplate flags can be excluded automatically")
    excluded = {flag["document_id"] for flag in flags}
    if len(excluded) != len(flags):
        raise ValueError("Duplicate flagged document IDs")
    output.mkdir(parents=True, exist_ok=False)
    hashes = {}
    counts = {}
    for partition in PARTITIONS:
        source = corpus / partition / "pretraining.jsonl"
        if hashlib.sha256(source.read_bytes()).hexdigest() != audit["output_sha256"][partition]:
            raise ValueError(f"Source corpus hash mismatch: {partition}")
        rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        selected = [row for row in rows if row["document_id"] not in excluded]
        folder = output / partition
        folder.mkdir()
        target = folder / "pretraining.jsonl"
        write_jsonl(target, selected)
        hashes[partition] = hashlib.sha256(target.read_bytes()).hexdigest()
        counts[partition] = Counter({"input_documents": len(rows),
                                     "excluded_page_boilerplate": len(rows) - len(selected),
                                     "eligible_documents": len(selected),
                                     "eligible_characters": sum(len(row["text"]) for row in selected)})
    if sum(count["excluded_page_boilerplate"] for count in counts.values()) != len(flags):
        raise ValueError("Some flagged documents were not found in the source corpus")
    result = {**audit, "status": "exported_pending_manual_quality_review",
              "parent_corpus": str(corpus.resolve()),
              "parent_audit_sha256": hashlib.sha256((corpus / "audit-report.json").read_bytes()).hexdigest(),
              "quality_filter": "Exclude full document when page boilerplate is detected",
              "output_sha256": hashes, "counts": counts}
    report_path = output / "audit-report.json"
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "training-approval-template.json").write_text(json.dumps({
        "approved_for_training": False,
        "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        "reviewer": "", "quality_review_notes": "",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"output": str(output.resolve()), "counts": counts,
            "output_sha256": hashes, "status": result["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-directory", type=Path, required=True)
    parser.add_argument("--quality-directory", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(filter_corpus(args.corpus_directory, args.quality_directory,
                                   args.output_directory), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
