"""Snapshot-bound citations. URLs and bibliographic metadata never come from model text."""

import hashlib
import re
from urllib.parse import urlsplit

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.evidence_policy import informative_answer, lexical_support, repetition_detected
from biodiversity_ai.llm.instruction_data import CITATION, REFUSAL


def is_refusal(answer):
    """Accept only complete known refusal forms, never appended factual claims."""
    forms = (REFUSAL, "Không đủ dữ liệu trong bằng chứng được cung cấp để trả lời.")
    return normalize(answer).strip(" .!?") in {normalize(text).strip(" .!?") for text in forms}


def snapshot_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def checked_url(value):
    if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("Missing or malformed source URL")
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Source URL must be http(s) without credentials")
    return value


def source_registry(evidence):
    registry = {}
    for item in evidence:
        number = str(item["number"])
        if not number.isdigit() or int(number) < 1 or number in registry:
            raise ValueError("Duplicate or invalid citation number")
        if not item.get("document_id") or not item.get("content", "").strip():
            raise ValueError("Citation needs a document ID and a nonempty source snapshot")
        url = checked_url(item.get("source_url"))
        metadata = item.get("metadata") or {}
        registry[number] = {"number": int(number), "document_id": item["document_id"],
                            "title": item["title"], "source_name": item.get("source_name"), "url": url,
                            "content_sha256": snapshot_hash(item["content"]),
                            "source_type": item.get("source_type", metadata.get("source_type", "source_snapshot")),
                            "external_url_verified": item.get("external_url_verified") is True}
        for field in ("doi", "authors", "year", "journal", "publication_title", "license", "retrieved_at"):
            value = item.get(field, metadata.get(field))
            if value is not None:
                registry[number][field] = value
    return registry


def source_response(answer, evidence, question=None, history=()):
    """Keep raw model output separate from the strict extractive presentation check.

    This does not prove the correct entity/intent, completeness or scientific truth.
    """
    try:
        registry = source_registry(evidence)
    except ValueError as error:
        return {"raw_model_answer": answer, "answer": REFUSAL, "sources": [],
                "accepted": False, "reason": str(error)}
    if is_refusal(answer):
        return {"raw_model_answer": answer, "answer": REFUSAL, "sources": [],
                "accepted": True, "reason": "model_refusal"}
    numbers = set(CITATION.findall(answer))
    reason = None
    if "http://" in answer.lower() or "https://" in answer.lower() or re.search(r"\bwww\.", answer, re.I):
        reason = "model_generated_url"
    elif not numbers or not numbers <= registry.keys():
        reason = "missing_or_invented_citation"
    elif repetition_detected(answer) or not informative_answer(answer, evidence):
        reason = "repeated_or_uninformative"
    elif not lexical_support(answer, evidence):
        reason = "claim_not_an_extract_from_cited_snapshot"
    if reason is None and question is not None:
        from biodiversity_ai.llm.evidence_policy import output_diagnostics
        reason = output_diagnostics(answer, evidence, question, history)["guard_reason"]
    return {"raw_model_answer": answer, "answer": REFUSAL if reason else answer,
            "sources": [] if reason else [registry[n] for n in sorted(numbers, key=int)],
            "accepted": reason is None, "reason": reason}
