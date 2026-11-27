"""Audit an exported pretraining corpus without changing or approving it."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re


PARTITIONS = ("train", "validation", "test")
NOISE = re.compile(r"\b(?:quảng cáo|quang cao|footer|đăng nhập|đăng ký|copyright|cookie)\b", re.I)


def review(corpus: Path, output: Path):
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite: {output}")
    report = json.loads((corpus / "audit-report.json").read_text(encoding="utf-8"))
    if report.get("status") != "exported_pending_manual_quality_review":
        raise ValueError("Corpus has not been exported")
    counts = {part: Counter() for part in PARTITIONS}
    flags = []
    entities = defaultdict(set)
    for partition in PARTITIONS:
        path = corpus / partition / "pretraining.jsonl"
        expected = report["output_sha256"][partition]
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Corpus hash mismatch: {partition}")
        with path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                row = json.loads(line)
                text = row["text"]
                counts[partition]["documents"] += 1
                counts[partition]["characters"] += len(text)
                entities[row["entity_id"]].add(partition)
                reasons = []
                if hashlib.sha256(text.encode("utf-8")).hexdigest() != row["content_sha256"]:
                    reasons.append("content_hash_mismatch")
                if "\ufffd" in text:
                    reasons.append("encoding_damage")
                if NOISE.search(text):
                    reasons.append("page_boilerplate")
                if not row.get("source_url") or not row.get("rights_evidence"):
                    reasons.append("missing_provenance")
                if len(text) < 80:
                    reasons.append("too_short")
                for reason in reasons:
                    counts[partition][reason] += 1
                if reasons:
                    flags.append({"partition": partition, "line": line_number,
                                  "document_id": row["document_id"], "reasons": reasons,
                                  "preview": text[:300]})
    leaks = sorted(key for key, parts in entities.items() if len(parts) > 1)
    result = {"corpus": str(corpus.resolve()), "counts": counts,
              "audit_report_sha256": hashlib.sha256((corpus / "audit-report.json").read_bytes()).hexdigest(),
              "cross_partition_entity_leakage": leaks,
              "flagged_documents": len(flags),
              "status": "review_required" if flags or leaks else "automated_checks_passed",
              "limitations": ["Automated checks do not validate scientific claims or grant rights.",
                              "A human must inspect flagged records and representative clean records."]}
    output.mkdir(parents=True, exist_ok=False)
    (output / "quality-report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / "flagged-documents.jsonl").open("x", encoding="utf-8") as stream:
        for flag in flags:
            stream.write(json.dumps(flag, ensure_ascii=False) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-directory", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(review(args.corpus_directory, args.output_directory),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
