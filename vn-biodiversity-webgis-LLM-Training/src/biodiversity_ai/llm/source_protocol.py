"""Frozen evaluation and checkpoint-bound diagnostic evidence before large training."""

from collections import defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from biodiversity_ai.llm.grounded_sources import source_response
from biodiversity_ai.llm.instruction_data import render_prompt
from biodiversity_ai.llm.source_context import input_view, reference_quality_reasons
from biodiversity_ai.llm.training_data import file_hash, records_hash

PROTOCOL = "source-diagnostic-gate-v1"
SCORING_FILES = ("source_assessment.py", "source_context.py", "source_repair_data.py",
                 "source_repair_training.py", "instruction_data.py", "grounded_sources.py",
                 "evidence_policy.py", "stac_transformer.py", "source_protocol.py", "source_diagnostic.py")


def scoring_fingerprint():
    return {name: file_hash(Path(__file__).parent / name) for name in SCORING_FILES}


def apply_reference_reviews(originals, reviews):
    indexed = {r["example_id"]: r for r in originals}
    changes = {}
    for review in reviews:
        identity = review["example_id"]
        if identity not in indexed or identity in changes:
            raise ValueError("Unknown or duplicate reference correction")
        original = indexed[identity]
        if original.get("should_abstain"):
            raise ValueError("Original refusals must remain unchanged")
        if (review.get("approved_for_evaluation") is not True or not str(review.get("reviewer", "")).strip()
                or review.get("original_record_sha256") != records_hash([original])):
            raise ValueError("Reference correction requires named approval bound to the original snapshot")
        corrected = {**deepcopy(original), "approved_answer": review["approved_answer"]}
        if reference_quality_reasons(corrected) or not source_response(corrected["approved_answer"], corrected["evidence"])["accepted"]:
            raise ValueError("Corrected reference must be a supported clean source extract")
        changes[identity] = (corrected, review)
    return [changes[r["example_id"]][0] if r["example_id"] in changes else deepcopy(r) for r in originals], [
        {"example_id": identity, "before": indexed[identity]["approved_answer"],
         "after": row["approved_answer"], "review": review} for identity, (row, review) in sorted(changes.items())]


def reference_review_templates(queue):
    return [{"example_id": q["example_id"], "original_record_sha256": records_hash([q["row"]]),
             "question": q["row"]["question"], "old_reference": q["row"]["approved_answer"],
             "evidence": q["row"].get("evidence", []), "reasons": q["reasons"],
             "approved_answer": "", "approved_for_evaluation": False, "reviewer": ""}
            for q in queue if q["partition"] == "validation"]


def select_probe(training_pool, tokenizer, context, positives=24, negatives=8):
    groups = defaultdict(list)
    rejected = 0
    for row in training_pool:
        view = input_view(row)
        if row.get("partition") != "train" or row.get("training_permitted") is not True:
            raise ValueError("Diagnostic pool must be the checkpoint's permitted training data")
        if reference_quality_reasons(row) or row.get("auxiliary_training_task"):
            rejected += 1
            continue
        prefix = len(tokenizer.encode(render_prompt(view), add_special_tokens=False).ids)
        target = len(tokenizer.encode(" " + row["approved_answer"], add_special_tokens=False).ids) + 1
        if target > 64 or prefix + target + 8 > context:
            rejected += 1
            continue
        if not row["expected_refusal"] and not source_response(row["approved_answer"], view["evidence"])["accepted"]:
            rejected += 1
            continue
        key = (bool(row["expected_refusal"]), row.get("section", "refusal"), row["kind"])
        groups[key].append(row)
    for rows in groups.values():
        rows.sort(key=lambda r: hashlib.sha256(r["example_id"].encode()).hexdigest())
    chosen, parents = [], set()
    for refusal, quota in ((False, positives), (True, negatives)):
        available = sorted(key for key in groups if key[0] == refusal)
        sections = sorted({key[1] for key in available})
        kinds = sorted({key[2] for key in available})
        keys = []
        if refusal:
            for kind in kinds:
                keys.append(next(key for key in available if key[2] == kind))
        elif kinds:
            for offset in range(len(kinds)):
                for index, section in enumerate(sections):
                    key = (False, section, kinds[(offset + index) % len(kinds)])
                    if key in groups and key not in keys:
                        keys.append(key)
        keys.extend(key for key in available if key not in keys)
        count = 0
        while count < quota:
            progress = False
            for key in keys:
                while groups[key] and groups[key][0].get("parent_example_id", groups[key][0]["example_id"]) in parents:
                    groups[key].pop(0)
                if not groups[key] or count >= quota:
                    continue
                row = deepcopy(groups[key].pop(0))
                parents.add(row.get("parent_example_id", row["example_id"]))
                row["diagnostic_origin"] = "checkpoint_training_pool"
                chosen.append(row)
                count += 1
                progress = True
            if not progress:
                break
    return chosen, {"selection_uses_model_answers": False, "max_target_tokens": 64,
                    "requested_positive": positives, "requested_negative": negatives,
                    "selected_positive": sum(not r["expected_refusal"] for r in chosen),
                    "selected_negative": sum(r["expected_refusal"] for r in chosen), "excluded": rejected}


def evaluation_freeze(data, coverage, audits, original_hash, correction_hash):
    from biodiversity_ai.llm.source_repair_data import CONVERSATION, NEGATIVES
    from biodiversity_ai.llm.source_assessment import assess
    required = set(CONVERSATION) | set(NEGATIVES) | {"direct", "distractor"}
    missing = {p: sorted(required - {r["kind"] for r in data[p]}) for p in ("development", "confirmation")}
    bounds = {}
    for part in ("development", "confirmation"):
        groups = defaultdict(list)
        for row in data[part]:
            check = assess(row, row["expected_answer"])
            attainable = bool(check["task_pass"])
            groups["kind:" + row["kind"]].append(attainable)
            if not row["expected_refusal"]:
                groups["section:" + row["section"]].append(attainable)
        bounds[part] = {name: {"cases": len(values), "maximum_raw_pass_rate": sum(values) / len(values),
            "required": 0.95 if name.removeprefix("kind:") in (*NEGATIVES, "original_refusal") else 0.8}
            for name, values in sorted(groups.items())}
    attainable = all(item["maximum_raw_pass_rate"] >= item["required"] for part in bounds.values() for item in part.values())
    return {"protocol": PROTOCOL, "partitions": {p: records_hash(data[p]) for p in ("development", "confirmation")},
            "original_validation_sha256": original_hash, "reference_corrections_sha256": correction_hash,
            "coverage": coverage, "donors": {p: audits[p] for p in ("development", "confirmation")},
            "scoring_code_sha256": scoring_fingerprint(),
            "thresholds": {"answerable": 0.8, "conversation": 0.8, "refusal": 0.95},
            "missing_task_families": missing,
            "context_reference_upper_bounds": bounds, "thresholds_attainable_with_selected_context": attainable,
            "previously_exposed_validation": True, "final_test_opened": False,
            "ready": bool(coverage["complete"] and attainable and not any(missing.values()) and all(audits[p]["passed"] for p in audits))}


def diagnostic_inputs(manifest):
    return {"checkpoint_sha256": manifest["source"]["sha256"],
            "checkpoint_training_pool_sha256": manifest["checkpoint_training_pool_sha256"],
            "probe_records_sha256": manifest["diagnostic_probe_sha256"],
            "new_training_records_sha256": manifest["data_audit"]["train"]["records_sha256"],
            "evaluation_freeze_sha256": manifest["evaluation_freeze_sha256"],
            "scoring_code_sha256": manifest["scoring_code_sha256"]}


def diagnostic_gate(report, inputs, freeze_ready, training_data_ready=True):
    positive, refusal = report["answerable"], report["refusal"]
    for group in (positive, refusal):
        count, correct = group["cases"], group["passed"]
        if type(count) is not int or type(correct) is not int or not 0 <= correct <= count:
            raise ValueError("Invalid diagnostic counts")
        expected_rate = correct / count if count else None
        if group["rate"] != expected_rate:
            raise ValueError("Diagnostic rate does not match counts")
    passed = bool(positive["cases"] >= 16 and refusal["cases"] >= 4
                  and positive["rate"] is not None and positive["rate"] >= 0.95
                  and refusal["rate"] is not None and refusal["rate"] >= 0.95)
    return {"protocol": PROTOCOL, "inputs": inputs, "reading_viability_passed": passed,
            "evaluation_ready": freeze_ready, "training_data_ready": training_data_ready,
            "large_training_permitted": passed and freeze_ready and training_data_ready,
            "raw_metrics": report, "human_scientific_review_complete": False, "release_ready": False}


def validate_training_gate(gate, manifest):
    if (gate.get("protocol") != PROTOCOL or gate.get("inputs") != diagnostic_inputs(manifest)
            or not gate.get("large_training_permitted") or not manifest.get("evaluation_ready")
            or not manifest.get("training_data_ready")):
        raise ValueError("Large training blocked: diagnostic failed, reference unresolved, or checkpoint/data/code/freeze changed")
    measured = diagnostic_gate(gate["raw_metrics"], gate["inputs"], True)
    audit = manifest["diagnostic_probe_audit"]
    if (gate["raw_metrics"]["answerable"]["cases"] != audit["selected_positive"]
            or gate["raw_metrics"]["refusal"]["cases"] != audit["selected_negative"]):
        raise ValueError("Diagnostic counts differ from the frozen probe")
    if not measured["large_training_permitted"]:
        raise ValueError("Diagnostic raw reading metrics do not meet the viability gate")


def verify_freeze(root, manifest, data):
    freeze = json.loads((root / "evaluation-freeze.json").read_text(encoding="utf-8"))
    if (file_hash(root / "evaluation-freeze.json") != manifest["evaluation_freeze_sha256"]
            or freeze["scoring_code_sha256"] != scoring_fingerprint()
            or freeze["scoring_code_sha256"] != manifest["scoring_code_sha256"]
            or ("evaluation_ready" in manifest and freeze["ready"] != manifest["evaluation_ready"])
            or any(records_hash(data[p]) != freeze["partitions"][p] for p in ("development", "confirmation"))):
        raise ValueError("Frozen evaluation or scoring code changed")
    return freeze
