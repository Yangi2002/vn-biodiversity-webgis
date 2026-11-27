"""Component diagnostics, with explicit separation from human factuality judgments."""

import re

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.evidence_policy import repetition_detected
from biodiversity_ai.llm.grounded_sources import is_refusal, source_response
from biodiversity_ai.llm.instruction_data import CITATION
from biodiversity_ai.llm.source_context import input_view, reference_quality_reasons


def assess(row, answer, finish_reason=None):
    view = input_view(row)
    refusal = is_refusal(answer)
    numbers = set(CITATION.findall(answer))
    expected_numbers = set(CITATION.findall(row["expected_answer"]))
    available = {str(e["number"]): e for e in view.get("evidence", [])}
    def plain(text):
        return normalize(CITATION.sub("", text)).strip(" .!?")
    expected = plain(row["expected_answer"])
    actual = plain(answer)
    reference_match = actual == expected
    presentation = source_response(answer, view.get("evidence", []))
    quality_valid = not reference_quality_reasons(row)
    lost_context = row.get("context_audit", {}).get("overflow", False) or not row.get("context_audit", {}).get("all_sources_retained", True)
    reference_too_long = not row["expected_refusal"] and not row.get("reference_audit", {}).get("fits_generation_budget", True)
    supported = bool(not refusal and presentation["accepted"] and presentation["sources"])
    claims = [plain(s) for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ỹ])", row["expected_answer"]) if plain(s)]
    claim_hits = sum(claim in actual for claim in claims)
    def numeric(text):
        return set(re.findall(r"(?<!\w)\d+(?:[.,]\d+)*(?!\w)", text))
    expected_numeric, actual_numeric = numeric(expected), numeric(actual)
    def units(text):
        return {re.sub(r"\s+", "", m).replace("–", "-") for m in re.findall(
            r"\d+(?:[.,]\d+)*(?:\s*[–-]\s*\d+(?:[.,]\d+)*)?\s*(?:mm|cm|km|kg|m|g|%)(?=\W|$)", text)}
    expected_units = units(expected)
    gold_docs = {e["document_id"] for e in row.get("evidence", []) if str(e["number"]) in expected_numbers}
    cited_docs = {available[n]["document_id"] for n in numbers if n in available}
    negations = [claim for claim in claims if re.search(r"\b(?:không|chưa|chẳng)\b", claim)]
    passed = (refusal if row["expected_refusal"] else
              not refusal and reference_match and numbers == expected_numbers and supported)
    if lost_context or reference_too_long or not quality_valid or finish_reason == "prompt_exceeds_context":
        passed = False
    return {"task_pass": bool(passed), "expected_refusal": row["expected_refusal"],
        "model_refused": refusal, "source_extract_verified": supported,
        "reference_extract_match": bool(not refusal and reference_match),
        "citation_match": bool(not refusal and numbers == expected_numbers),
        "citation_numbers_valid": bool(numbers and numbers <= available.keys()),
        "entity_reference_proxy": bool(cited_docs and cited_docs <= gold_docs) if not row["expected_refusal"] else None,
        "intent_reference_proxy": True if not refusal and reference_match else None,
        "reference_claims": len(claims), "literal_claims_present": claim_hits if not refusal else 0,
        "literal_completeness": claim_hits / len(claims) if claims and not refusal else 0.0,
        "numeric_reference_match": expected_numeric <= actual_numeric if expected_numeric and not refusal else None,
        "number_unit_reference_match": expected_units <= units(actual) if expected_units and not refusal else None,
        "extra_numbers_for_review": sorted(actual_numeric - expected_numeric) if not refusal else [],
        "negation_reference_match": all(n in actual for n in negations) if negations and not refusal else None,
        "repetition_detected": repetition_detected(answer), "finish_reason": finish_reason,
        "reference_quality_valid": quality_valid, "context_lost": lost_context,
        "reference_generation_budget_exceeded": reference_too_long,
        "reference_visible_in_selected_sources": (source_response(row["expected_answer"], view.get("evidence", []))["accepted"]
                                                  if not row["expected_refusal"] else None),
        "scientific_factuality": None, "semantic_completeness": None,
        "components_are_proxies_not_human_review": True}
