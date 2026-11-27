"""Verify a human-accepted corpus snapshot before training STAC_BOT."""

import hashlib
import json
from pathlib import Path


PARTITIONS = ("train", "validation", "test")


def records_hash(records) -> str:
    """Hash JSON record content independently of key order and OS line endings."""
    digest = hashlib.sha256()
    for row in records:
        digest.update(json.dumps(row, sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_approved_corpus(corpus: Path, approval_path: Path) -> dict:
    report_path = corpus / "audit-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "exported_pending_manual_quality_review":
        raise ValueError("AI02 corpus has not been exported")
    if report.get("cross_partition_leakage"):
        raise ValueError("Cross-partition leakage must be resolved")
    approval = json.loads(approval_path.read_text(encoding="utf-8"))
    if (approval.get("approved_for_training") is not True
            or not str(approval.get("reviewer") or "").strip()
            or not str(approval.get("quality_review_notes") or "").strip()
            or approval.get("report_sha256") != file_hash(report_path)):
        raise ValueError("Corpus quality approval is missing or stale")
    for partition in PARTITIONS:
        expected = report.get("output_sha256", {}).get(partition)
        path = corpus / partition / "pretraining.jsonl"
        if not expected or file_hash(path) != expected:
            raise ValueError(f"Corpus hash mismatch: {partition}")
    return report


def load_audited_corpus_for_tokenizer(corpus: Path, quality_path: Path) -> dict:
    """Allow vocabulary estimation after reproducible checks, not model pretraining."""
    report_path = corpus / "audit-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    if (report.get("status") != "exported_pending_manual_quality_review"
            or quality.get("status") != "automated_checks_passed"
            or quality.get("corpus") != str(corpus.resolve())
            or quality.get("audit_report_sha256") != file_hash(report_path)
            or quality.get("flagged_documents") != 0
            or quality.get("cross_partition_entity_leakage")):
        raise ValueError("Corpus quality audit is missing, failed or stale")
    for partition in PARTITIONS:
        path = corpus / partition / "pretraining.jsonl"
        if (file_hash(path) != report.get("output_sha256", {}).get(partition)
                or quality.get("counts", {}).get(partition, {}).get("documents", 0) < 1):
            raise ValueError(f"Corpus hash or count mismatch: {partition}")
    return report


def iter_texts(path: Path):
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row.get("text"), str) or not row["text"].strip():
                raise ValueError(f"Missing text at {path}:{line_number}")
            yield row["text"]
