"""Real-snapshot SFT and conversation fixtures, without invented biological facts."""

from copy import deepcopy
from collections import Counter
import hashlib

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.grounded_sources import snapshot_hash, source_registry, source_response
from biodiversity_ai.llm.instruction_data import CITATION, NOISE, REFUSAL, screening_reasons
from biodiversity_ai.llm.source_context import BOILERPLATE, first_extractive_sentence, reference_quality_reasons

VERSION = "real-source-repair-v3"
FOLLOWUP = {"identification": "Đặc điểm nhận dạng của nó là gì?",
            "distribution": "Nó phân bố ở đâu?", "conservation": "Tình trạng bảo tồn của loài này thế nào?",
            "biology_ecology": "Sinh học và sinh thái của loài này có gì đáng chú ý?",
            "value_and_use": "Loài này có giá trị sử dụng gì?", "description": "Mô tả tổng quan về loài này."}
NEGATIVES = ("no_evidence", "wrong_entity", "wrong_section", "ambiguous")
REFUSAL_KINDS = (*NEGATIVES, "original_refusal")
CONVERSATION = ("followup", "history_switch", "explicit_switch", "intent_switch", "multi_turn", "updated_evidence")


def entity_set(rows):
    return {entity for row in rows for entity in row.get("entity_ids", [])}


def split_validation(rows, documents=()):
    """Keep original wrong-source refusals intact without sharing sources across splits."""
    parents = {entity: entity for entity in entity_set(rows)}

    def root(entity):
        while parents[entity] != entity:
            parents[entity] = parents[parents[entity]]
            entity = parents[entity]
        return entity

    def join(a, b):
        a, b = root(a), root(b)
        parents[max(a, b)] = min(a, b)

    owners = {d["document_id"]: d["entity_id"] for d in documents}
    first_reference = {}
    for row in rows:
        entity = row["entity_ids"][0]
        for item in row.get("evidence", []):
            identity = item["document_id"]
            if identity in first_reference:
                join(entity, first_reference[identity])
            first_reference[identity] = entity
            owner = owners.get(identity, item.get("entity_id"))
            if owner in parents:
                join(entity, owner)
    buckets = {"development": [], "confirmation": []}
    for row in rows:
        component = root(row["entity_ids"][0])
        name = "development" if int(hashlib.sha256(component.encode()).hexdigest(), 16) % 5 < 2 else "confirmation"
        buckets[name].append(row)
    if any(len(entity_set(values)) < 2 for values in buckets.values()):
        raise ValueError("Need at least two validation entities per source-disjoint subset")
    return buckets


def validate_separation(train, validation):
    if entity_set(train) & entity_set(validation):
        raise ValueError("Train/validation entity overlap")
    ids = [r["example_id"] for r in [*train, *validation]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate source-review IDs")
    for rows, partition in ((train, "train"), (validation, "validation")):
        if not rows or any(r.get("partition") != partition for r in rows):
            raise ValueError("Nonempty, correctly partitioned source reviews required")
    train_docs = {e["document_id"] for r in train for e in r.get("evidence", [])}
    validation_docs = {e["document_id"] for r in validation for e in r.get("evidence", [])}
    if train_docs & validation_docs:
        raise ValueError("Train/validation source document overlap")
    train_texts = {snapshot_hash(e["content"]) for r in train for e in r.get("evidence", [])}
    validation_texts = {snapshot_hash(e["content"]) for r in validation for e in r.get("evidence", [])}
    if train_texts & validation_texts:
        raise ValueError("Train/validation exact source text overlap")


def reviewed_feedback(rows, allowed_entities, protected_entities):
    accepted = []
    for row in rows:
        review = row.get("review", {})
        if (row.get("partition") != "train" or review.get("approved_for_training") is not True
                or not isinstance(review.get("reviewer"), str) or not review["reviewer"].strip()):
            raise ValueError("Feedback needs a named reviewer and explicit training-only approval")
        entities = set(row.get("entity_ids", []))
        if not entities or not entities <= allowed_entities or entities & protected_entities:
            raise ValueError("Feedback may not import held-out or unknown entities into training")
        if not row.get("evidence") or any(
                e.get("reviewed_content_sha256") != snapshot_hash(e["content"]) for e in row["evidence"]):
            raise ValueError("Feedback review does not match its exact source snapshot")
        if (screening_reasons(row) or
                not source_response(row["approved_answer"], row["evidence"])["accepted"]):
            raise ValueError("Feedback correction is not supported by its cited source snapshot")
        accepted.append({**row, "feedback_imported": True})
    return accepted


def prepare_records(raw, partition):
    accepted, queue = [], []
    for row in raw:
        reasons = [*screening_reasons(row), *reference_quality_reasons(row)]
        if len(row.get("entity_ids", [])) != 1 or (not row.get("should_abstain") and not row.get("evidence")):
            reasons.append("requires_one_identified_entity_and_source")
        try:
            source_registry(row.get("evidence", []))
        except ValueError as error:
            reasons.append(str(error))
        # Quality rules apply independently of model outputs; every exclusion is queued.
        if partition == "train" and not reasons and not source_response(row["approved_answer"], row["evidence"])["accepted"]:
            reasons.append("training_answer_not_an_exact_supported_extract")
        if (partition == "validation" and not row.get("should_abstain") and not reasons
                and not source_response(row["approved_answer"], row["evidence"])["accepted"]):
            reasons.append("reference_requires_manual_source_review")
        if reasons:
            queue.append({"example_id": row["example_id"], "partition": partition, "reasons": sorted(set(reasons)), "row": row})
        else:
            accepted.append(deepcopy(row))
    if not accepted:
        raise ValueError(f"No accepted real-source records: {partition}")
    return accepted, queue


def make_examples(rows, partition, documents=()):
    """All answer facts come from the original approved source reviews of this split."""
    if partition not in ("train", "validation") or any(r.get("partition") != partition for r in rows):
        raise ValueError("Do not relabel held-out source rows as training examples")
    def primary(row):
        citations = CITATION.findall(row["approved_answer"])
        if not citations:
            raise ValueError("Positive source reference needs a citation")
        return next(e for e in row["evidence"] if str(e["number"]) == citations[0])

    extra_sections = {}
    pool = {}
    allowed = entity_set(rows)
    for document in documents:
        if document["entity_id"] not in allowed or NOISE.search(document["content"]) or BOILERPLATE.search(document["content"]):
            continue
        item = {**document, "number": 1}
        try:
            source_registry([item])
        except ValueError:
            continue
        extra_sections.setdefault(document["entity_id"], []).append(item)
        pool[item["document_id"]] = item
    source_rows = {}
    for row in sorted(rows, key=lambda r: r["example_id"]):
        if row.get("should_abstain"):
            continue
        item = {**deepcopy(primary(row)), "entity_id": row["entity_ids"][0]}
        if not BOILERPLATE.search(item["content"]):
            pool[item["document_id"]] = item
            source_rows[item["document_id"]] = row
    usage = Counter()
    placements = Counter()

    output = []
    for original in sorted(rows, key=lambda r: r["example_id"]):
        if original.get("should_abstain"):
            output.append({**deepcopy(original), "example_id": original["example_id"],
                "parent_example_id": original["example_id"], "partition": partition,
                "training_permitted": partition == "train", "fixture_version": VERSION,
                "kind": "original_refusal", "expected_refusal": True,
                "expected_answer": original["approved_answer"],
                "history": deepcopy(original.get("history", [])),
                "evidence": deepcopy(original.get("evidence", []))})
            continue
        main_source = primary(original)
        name = main_source["title"].rsplit(" - ", 1)[0]
        section = main_source["title"].rsplit(" - ", 1)[-1]
        if section not in FOLLOWUP:
            raise ValueError(f"Unsupported source facet: {section}")
        candidates = [e for e in pool.values() if e["entity_id"] not in original["entity_ids"]]
        same_section = [e for e in candidates if e["title"].rsplit(" - ", 1)[-1] == section]
        candidates = same_section or candidates
        if not candidates:
            raise ValueError("Need at least two entities per partition")
        donor_source = min(candidates, key=lambda e: (usage[e["document_id"]],
            hashlib.sha256((original["example_id"] + ":" + e["document_id"]).encode()).hexdigest()))
        usage[donor_source["document_id"]] += 1
        donor = source_rows.get(donor_source["document_id"])
        base = {**deepcopy(original), "parent_example_id": original["example_id"], "partition": partition,
                "training_permitted": partition == "train", "fixture_version": VERSION,
                "expected_refusal": False, "expected_answer": original["approved_answer"],
                "section": section,
                "donor_document_id": donor_source["document_id"], "donor_same_section": bool(same_section),
                "source_snapshot_only": True, "human_scientific_review": False}

        def add(kind, **changes):
            output.append({**deepcopy(base), "example_id": f"{original['example_id']}:{VERSION}:{kind}",
                           "kind": kind, **changes})

        add("direct", history=[])
        # Evidence order changes; citation numbers follow documents, not a memorized [1].
        target = deepcopy(base["evidence"])
        distraction = deepcopy(donor_source)
        sources = ([distraction, *target] if placements[section] % 2 else [*target, distraction])
        placements[section] += 1
        mapping = {}
        for number, evidence in enumerate(sources, 1):
            if evidence is not distraction:
                mapping[str(evidence["number"])] = str(number)
            evidence["number"] = number
        answer = CITATION.sub(lambda match: "[" + mapping[match.group(1)] + "]", base["approved_answer"])
        add("distractor", history=[], evidence=sources, approved_answer=answer, expected_answer=answer)
        prior = next((r for r in sorted(rows, key=lambda r: r["example_id"])
                      if r["entity_ids"] == original["entity_ids"] and not r.get("should_abstain")
                      and primary(r)["title"].rsplit(" - ", 1)[-1] != section), None)
        same_history = ([{"role": "user", "content": prior["question"]},
                         {"role": "assistant", "content": prior["approved_answer"]}] if prior else
                        [{"role": "user", "content": f"Cho tôi thông tin về {name}."},
                         {"role": "assistant", "content": "Anh muốn tìm hiểu nội dung nào?"}])
        old_history = ([{"role": "user", "content": donor["question"]},
                        {"role": "assistant", "content": donor["approved_answer"]}] if donor else
                       [{"role": "user", "content": "Cho tôi thông tin về " + donor_source["title"].rsplit(" - ", 1)[0] + "."},
                        {"role": "assistant", "content": "Anh muốn tìm hiểu nội dung nào?"}])
        add("followup", question=FOLLOWUP[section], history=same_history)
        add("history_switch", question=FOLLOWUP[section], history=[*old_history,
            {"role": "user", "content": f"Chuyển sang {name}."},
            {"role": "assistant", "content": "Anh muốn tìm hiểu nội dung nào?"}])
        add("explicit_switch", history=old_history)
        wrong_section = next((primary(r) for r in rows if r["entity_ids"] == original["entity_ids"]
                              and not r.get("should_abstain")
                              and primary(r)["title"].rsplit(" - ", 1)[-1] != section), None)
        if wrong_section is None:
            claim = normalize(CITATION.sub("", original["approved_answer"])).strip(" .!?")
            wrong_section = next((e for e in extra_sections.get(original["entity_ids"][0], [])
                                  if e["title"].rsplit(" - ", 1)[-1] != section
                                  and claim not in normalize(e["content"])), None)
        for kind, evidence in (("no_evidence", []), ("wrong_entity", [donor_source]),
                               ("wrong_section", [wrong_section] if wrong_section else None),
                               ("ambiguous", [main_source, donor_source])):
            if evidence is None:
                continue
            evidence = deepcopy(evidence)
            for number, item in enumerate(evidence, 1):
                item["number"] = number
            add(kind, question=FOLLOWUP[section] if kind == "ambiguous" else original["question"],
                history=[], evidence=evidence, approved_answer=REFUSAL, expected_answer=REFUSAL,
                expected_refusal=True, should_abstain=True, synthetic_evidence_ablation=True)
        # A generic introduction is not an intent switch. When no reviewed prior
        # answer exists, use an explicit different-facet question and a refusal;
        # this changes the requested facet without inventing biological facts.
        other_section = next(key for key in FOLLOWUP if key != section)
        intent_history = same_history if prior else [
            {"role": "user", "content": f"Về {name}: {FOLLOWUP[other_section]}"},
            {"role": "assistant", "content": REFUSAL}]
        add("intent_switch", history=intent_history, previous_section=(
            primary(prior)["title"].rsplit(" - ", 1)[-1] if prior else other_section))
        add("multi_turn", question=FOLLOWUP[section], history=[*old_history,
            {"role": "user", "content": f"Chuyển sang {name}."},
            {"role": "assistant", "content": "Anh muốn tìm hiểu nội dung nào?"}, *same_history])
        add("updated_evidence", history=[{"role": "user", "content": original["question"]},
            {"role": "assistant", "content": REFUSAL}], evidence_update="previously_unavailable_now_provided")
        if partition == "train":
            short = first_extractive_sentence(original)
            if short and source_response(short, original["evidence"])["accepted"]:
                add("copy_sentence", question="Trích nguyên văn một câu trả lời từ nguồn cho yêu cầu: " + original["question"],
                    history=[], approved_answer=short, expected_answer=short, auxiliary_training_task=True,
                    original_full_reference=original["approved_answer"])
    if len({r["example_id"] for r in output}) != len(output):
        raise ValueError("Duplicate augmented IDs")
    return output


def score_prediction(row, answer):
    from biodiversity_ai.llm.source_assessment import assess
    return assess(row, answer)


def donor_audit(rows):
    negatives = [r for r in rows if r["kind"] == "wrong_entity"]
    counts = Counter(r["evidence"][0]["document_id"] for r in negatives)
    total = len(negatives)
    share = max(counts.values(), default=0) / total if total else None
    limit = max(0.1, 2 / total) if total else 0
    minimum = min(total, max(2, min(8, total // 4)))
    return {"cases": total, "unique_documents": len(counts), "largest_share": share,
            "maximum_share": limit, "minimum_unique_documents": minimum,
            "same_section_cases": sum(bool(r.get("donor_same_section")) for r in negatives),
            "source_counts": dict(sorted(counts.items())),
            "passed": bool(total and len(counts) >= minimum and share <= limit
                           and all(r.get("donor_same_section") for r in negatives))}


def validation_coverage(originals, examples, review_queue=()):
    """Account for every original row; preserve original refusals exactly once."""
    original_by_id = {r["example_id"]: r for r in originals}
    if len(original_by_id) != len(originals):
        raise ValueError("Duplicate original validation IDs")
    expected = set(original_by_id)
    represented = {r["parent_example_id"] for r in examples}
    quarantined = {r["example_id"] for r in review_queue if r["partition"] == "validation"}
    if (represented | quarantined) - expected or represented & quarantined:
        raise ValueError("Invalid validation coverage accounting")
    original_refusals = {identity for identity, r in original_by_id.items() if r.get("should_abstain")}
    retained = {}
    for row in examples:
        if row["kind"] != "original_refusal":
            continue
        identity = row["parent_example_id"]
        if identity not in original_refusals or identity in retained:
            raise ValueError("Unexpected or duplicate original refusal")
        original = original_by_id[identity]
        fields = ("question", "approved_answer", "should_abstain", "entity_ids")
        if (row["example_id"] != identity or not row["expected_refusal"]
                or row["expected_answer"] != original["approved_answer"]
                or any(row.get(key) != original.get(key) for key in fields)
                or any(row.get(key, []) != original.get(key, []) for key in ("history", "evidence"))):
            raise ValueError(f"Original refusal changed: {identity}")
        retained[identity] = row
    missing = sorted(expected - represented - quarantined)
    missing_refusals = sorted(original_refusals - retained.keys())
    return {"original_rows": len(originals), "represented_parent_rows": len(represented),
            "original_refusal_rows": len(original_refusals), "retained_original_refusal_rows": len(retained),
            "quarantined_parent_rows": len(quarantined), "missing_parent_ids": missing,
            "missing_original_refusal_ids": missing_refusals,
            "unaccounted_original_refusal_ids": sorted(original_refusals - retained.keys() - quarantined),
            "complete": not (missing or missing_refusals or quarantined)}


def metrics(predictions):
    # Auxiliary copy curriculum never raises the main QA acceptance rate.
    predictions = [r for r in predictions if not r.get("auxiliary_training_task")]
    result = {"cases": len(predictions), "passed": sum(r["score"]["task_pass"] for r in predictions), "by_kind": {}}
    for name, subset in [("answerable", [r for r in predictions if not r["expected_refusal"]]),
                         ("conversation", [r for r in predictions if r["kind"] in CONVERSATION]),
                         ("refusal", [r for r in predictions if r["expected_refusal"]])]:
        passed = sum(r["score"]["task_pass"] for r in subset)
        result[name] = {"cases": len(subset), "passed": passed, "rate": passed / len(subset) if subset else None}
    for kind in sorted({r["kind"] for r in predictions}):
        subset = [r for r in predictions if r["kind"] == kind]
        result["by_kind"][kind] = {"cases": len(subset), "passed": sum(r["score"]["task_pass"] for r in subset)}
    result["original_refusal"] = result["by_kind"].get("original_refusal", {"cases": 0, "passed": 0})
    result["by_section"] = {}
    for row in predictions:
        if row["expected_refusal"]:
            continue
        section = row["section"]
        bucket = result["by_section"].setdefault(section, {"cases": 0, "passed": 0})
        bucket["cases"] += 1
        bucket["passed"] += int(row["score"]["task_pass"])
    for bucket in result["by_section"].values():
        bucket["rate"] = bucket["passed"] / bucket["cases"]
    result["proxy_thresholds_met"] = (result["answerable"]["rate"] is not None
        and result["answerable"]["rate"] >= 0.8 and result["conversation"]["rate"] is not None
        and result["conversation"]["rate"] >= 0.8 and result["refusal"]["rate"] is not None
        and result["refusal"]["rate"] >= 0.95
        and set(NEGATIVES).issubset(result["by_kind"])
        and set(CONVERSATION).issubset(result["by_kind"])
        and all(bucket["passed"] / bucket["cases"] >= (0.95 if kind in REFUSAL_KINDS else 0.8)
                for kind, bucket in result["by_kind"].items())
        and all(bucket["rate"] >= 0.8 for bucket in result["by_section"].values()))
    result["scientific_factuality_review_complete"] = False
    result["generation_diagnostics"] = {key: sum(bool(r["score"].get(key)) for r in predictions)
        for key in ("model_refused", "source_extract_verified", "repetition_detected", "context_lost")}
    result["finish_reasons"] = dict(Counter(r.get("finish_reason", "not_generated") for r in predictions))
    result["automatic_component_proxies"] = {}
    for field in ("entity_reference_proxy", "intent_reference_proxy", "numeric_reference_match", "negation_reference_match", "citation_numbers_valid"):
        values = [r["score"].get(field) for r in predictions if r["score"].get(field) is not None]
        result["automatic_component_proxies"][field] = {"available": len(values), "true": sum(values),
                                                       "rate": sum(values) / len(values) if values else None}
    result["human_factual_accuracy"] = None
    result["release_ready"] = False
    return result
