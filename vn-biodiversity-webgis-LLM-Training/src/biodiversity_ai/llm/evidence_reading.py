"""Small synthetic development probes for reading CURRENT evidence, not world knowledge.

These cases are never a training dataset or a final-test factuality benchmark.
Paired cases change one fact while keeping the question unchanged.
"""

import re

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.evidence_policy import informative_answer, lexical_support, repetition_detected
from biodiversity_ai.llm.instruction_data import CITATION, REFUSAL

READING_VERSION = "synthetic-evidence-reading-v1"


def reading_cases():
    name = "Loài mẫu Alpha"
    cases = []

    def add(identity, section, question, content, answer, spans=(), forbidden=(), pair=None,
            evidence=None, refusal=False, history=None):
        evidence = ([{"number": 1, "title": f"{name} - {section}", "content": content,
                      "source_name": "self_authored_synthetic_fixture"}]
                    if evidence is None else evidence)
        cases.append({"example_id": identity, "partition": "validation", "question": question,
                      "history": history or [], "evidence": evidence,
                      "expected_answer": answer, "required_spans": list(spans),
                      "forbidden_spans": list(forbidden), "expected_refusal": refusal,
                      "required_citations": [] if refusal else [str(evidence[-1]["number"])],
                      "pair_id": pair, "synthetic": True, "training_permitted": False,
                      "fixture_version": READING_VERSION})

    question = f"{name} có đặc điểm nhận dạng như thế nào?"
    for size, other in [(70, 170), (170, 70)]:
        add(f"size-{size}", "identification", question, f"{name}\nVỏ dài {size} mm.",
            f"Vỏ dài {size} mm. [1]", [f"{size} mm"], [f"{other} mm"], "size")
    question = f"{name} phân bố ở đâu?"
    for location, other in [("Hà Giang", "Đồng Nai"), ("Đồng Nai", "Hà Giang")]:
        add(f"location-{len(cases)}", "distribution", question,
            f"{name}\nChỉ ghi nhận tại {location}.", f"Chỉ ghi nhận tại {location}. [1]",
            [location], [other], "location")
    question = f"Sinh học và sinh thái của {name} có gì đáng chú ý?"
    for time, other in [("ban ngày", "ban đêm"), ("ban đêm", "ban ngày")]:
        add(f"activity-{len(cases)}", "biology_ecology", question,
            f"{name}\nKiếm ăn {time}.", f"Kiếm ăn {time}. [1]", [time], [other], "activity")
    question = f"Tình trạng và biện pháp bảo tồn {name} là gì?"
    for status, other in [("VU", "EN"), ("EN", "VU")]:
        add(f"status-{status}", "conservation", question,
            f"{name}\nTình trạng: {status}. Biện pháp: Bảo vệ sinh cảnh.",
            f"Tình trạng: {status}. Biện pháp: Bảo vệ sinh cảnh. [1]",
            [status, "Bảo vệ sinh cảnh"], [other], "status")
    question = f"{name} có giá trị hoặc công dụng gì?"
    for value, other in [("Nuôi làm cảnh", "Không có thông tin"), ("Không có thông tin về công dụng", "Nuôi làm cảnh")]:
        add(f"use-{len(cases)}", "value_and_use", question, f"{name}\n{value}.",
            f"{value}. [1]", [value], [other], "use")
    question = f"{name} có đặc điểm nhận dạng như thế nào?"
    for fact, forbidden in [("Có độc", "không có độc"), ("Không có độc", "có độc")]:
        # Negation is scored as a full expected span, not a substring ban: the
        # positive phrase necessarily occurs inside the negative phrase.
        add(f"negation-{len(cases)}", "identification", question, f"{name}\n{fact}.",
            f"{fact}. [1]", [fact], [], "negation")
        cases[-1]["exact_claim"] = fact
    add("empty-evidence", "distribution", f"{name} phân bố ở đâu?", "", REFUSAL,
        evidence=[], refusal=True)
    add("wrong-species", "distribution", f"{name} phân bố ở đâu?", "", REFUSAL,
        evidence=[{"number": 1, "title": "Loài mẫu Beta - distribution",
                   "content": "Loài mẫu Beta sống tại Đồng Nai.", "source_name": "synthetic"}], refusal=True)
    add("wrong-section", "distribution", f"{name} phân bố ở đâu?", "", REFUSAL,
        evidence=[{"number": 1, "title": f"{name} - identification",
                   "content": "Vỏ dài 70 mm.", "source_name": "synthetic"}], refusal=True)
    add("citation-two", "identification", f"{name} có đặc điểm nhận dạng như thế nào?", "",
        "Vỏ dài 70 mm. [2]", ["70 mm"], ["170 mm"], evidence=[
            {"number": 1, "title": "Loài mẫu Beta - identification", "content": "Vỏ dài 170 mm.", "source_name": "synthetic"},
            {"number": 2, "title": f"{name} - identification", "content": "Vỏ dài 70 mm.", "source_name": "synthetic"}])
    add("history-followup", "distribution", "Nó phân bố ở đâu?", f"{name}\nChỉ ghi nhận tại Hà Giang.",
        "Chỉ ghi nhận tại Hà Giang. [1]", ["Hà Giang"], ["Đồng Nai"], history=[
            {"role": "user", "content": f"Hãy mô tả tổng quan về {name}."},
            {"role": "assistant", "content": f"{name} có vỏ."}])
    return cases


def guard_challenges():
    """Candidate answers are hand-authored controls; none are model results."""
    cases = {r["example_id"]: r for r in reading_cases()}
    challenges = []
    for row in cases.values():
        if not row["expected_refusal"]:
            challenges.append({"case": row, "answer": row["expected_answer"], "allow": True})
    size = cases["size-70"]
    for answer in ["", "[1]", "Loài này. [1]", "Tình trạng: Loài này. [1]",
                   "Loài mẫu Alpha. [1]", "Có đặc điểm. [1]", "Vỏ dài 170 mm. [1]",
                   "Vỏ dài 70 mm. [9]", "Vỏ dài 70 mm.", "Vỏ dài 70 mm. Có độc. [1]"]:
        challenges.append({"case": size, "answer": answer, "allow": False})
    negative = next(r for r in cases.values() if r.get("exact_claim") == "Không có độc")
    challenges.append({"case": negative, "answer": "Có độc. [1]", "allow": False})
    longer = cases["size-170"]
    challenges.append({"case": longer, "answer": "Vỏ dài 70 mm. [1]", "allow": False})
    for identity in ("wrong-species", "wrong-section", "empty-evidence"):
        challenges.append({"case": cases[identity], "answer": "Vỏ dài 70 mm. [1]", "allow": False})
    return challenges


def score_reading_answer(case, answer):
    """Exact synthetic task checks only. Never substitutes a guarded answer."""
    plain = normalize(CITATION.sub("", answer)).strip(" .!?")
    refusal = bool(re.search(r"không đủ (?:thông tin|dữ liệu)|chưa có thông tin", plain))
    citations = set(CITATION.findall(answer))
    if case["expected_refusal"]:
        passed = refusal and not citations
        return {"task_pass": passed, "expected_refusal": True, "model_refused": refusal}
    def contains(span):
        return re.search(r"(?<!\w)" + re.escape(normalize(span)) + r"(?!\w)", plain) is not None
    required = all(contains(s) for s in case["required_spans"])
    forbidden = any(contains(s) for s in case["forbidden_spans"])
    exact_claim = "exact_claim" not in case or plain == normalize(case["exact_claim"])
    informative = informative_answer(answer, case["evidence"])
    supported = lexical_support(answer, case["evidence"])
    valid_citations = citations == set(case["required_citations"])
    passed = (not refusal and required and not forbidden and exact_claim and informative
              and supported and valid_citations and not repetition_detected(answer))
    return {"task_pass": bool(passed), "expected_refusal": False, "model_refused": refusal,
            "required_fact_present": required, "forbidden_fact_present": forbidden,
            "citation_match": valid_citations, "informative": informative,
            "lexically_supported": supported, "exact_claim_match": exact_claim}


def summarize_reading(rows):
    pairs = {}
    for row in rows:
        if row.get("pair_id"):
            pairs.setdefault(row["pair_id"], []).append(row["score"]["task_pass"])
    return {"cases": len(rows), "task_pass": sum(r["score"]["task_pass"] for r in rows),
            "pair_results": {p: all(values) and len(values) == 2 for p, values in pairs.items()},
            "synthetic_diagnostic_only": True, "release_ready": False}
