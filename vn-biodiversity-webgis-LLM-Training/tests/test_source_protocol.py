from copy import deepcopy
from types import SimpleNamespace

import pytest

from biodiversity_ai.llm.ai05_evaluation import write_json
from biodiversity_ai.llm.grounded_sources import snapshot_hash
from biodiversity_ai.llm.instruction_data import REFUSAL, render_prompt
from biodiversity_ai.llm.source_assessment import assess
from biodiversity_ai.llm.source_context import clean_spans, encode_source_example, input_view, pack_context
from biodiversity_ai.llm.source_protocol import (
    apply_reference_reviews, diagnostic_gate, diagnostic_inputs, evaluation_freeze, reference_review_templates,
    scoring_fingerprint, select_probe, validate_training_gate, verify_freeze,
)
from biodiversity_ai.llm.source_repair_data import donor_audit, make_examples, metrics, prepare_records
from biodiversity_ai.llm.training_data import file_hash, records_hash


class Words:
    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(ids=list(range(len(text.split()))))
    def token_to_id(self, name):
        return 1


def row(index=0, part="train", section="identification"):
    name = f"Loài kiểm thử {index}"
    claim = f"Vỏ dài {70 + index} mm. Không có độc."
    return {"example_id": f"{part}-{index}-{section}", "partition": part,
        "entity_ids": [f"species:{part}:{index}"], "question": f"Đặc điểm nhận dạng của {name} là gì?",
        "intent": section, "approved": True, "should_abstain": False, "approved_answer": claim + " [1]",
        "evidence": [{"number": 1, "document_id": f"doc:{part}:{index}:{section}", "entity_id": f"species:{part}:{index}",
            "title": f"{name} - {section}", "content": name + "\n" + claim,
            "source_url": f"https://example.org/{part}/{index}", "source_name": "fixture"}]}


def test_donors_are_diverse_same_facet_wrong_entity_and_order_independent():
    originals = [row(i) for i in range(40)]
    examples = make_examples(originals, "train")
    negatives = [r for r in examples if r["kind"] == "wrong_entity"]
    assert all(r["evidence"][0]["entity_id"] not in r["entity_ids"] and r["donor_same_section"] for r in negatives)
    audit = donor_audit(examples)
    assert audit["passed"] and audit["unique_documents"] >= 8 and audit["largest_share"] <= 0.1
    reverse = make_examples(list(reversed(originals)), "train")
    def donor_map(rows):
        return {r["example_id"]: r["donor_document_id"] for r in rows if r["kind"] == "wrong_entity"}
    assert donor_map(examples) == donor_map(reverse)
    collapsed = deepcopy(negatives)
    for r in collapsed:
        r["evidence"][0]["document_id"] = "one-fixed-donor"
    assert not donor_audit(collapsed)["passed"]


def test_footer_reference_is_quarantined_and_source_spans_keep_original_offsets():
    raw = [row(0, "validation"), row(1, "validation")]
    raw[0]["approved_answer"] = "Web Admin. Documentation and reference sources. [1]"
    accepted, queue = prepare_records(raw, "validation")
    assert len(accepted) == 1 and queue[0]["example_id"] == raw[0]["example_id"]
    assert "reference_contains_website_boilerplate" in queue[0]["reasons"]
    template = reference_review_templates(queue)[0]
    assert template["approved_for_evaluation"] is False and not template["approved_answer"]
    text = "Loài mẫu\nWeb Admin. Tin mới cập nhật.\nVỏ dài 70 mm. Không có độc."
    spans = clean_spans(text, Words(), 30)
    assert spans
    for span in spans:
        excerpt = text[span["start"]:span["end"]]
        assert "Web Admin" not in excerpt and "Tin mới" not in excerpt
    assert any("Không có độc" in text[s["start"]:s["end"]] for s in spans)


def test_reference_corrections_are_explicit_reviewed_snapshot_bound_and_logged():
    original = row(0, "validation")
    original["approved_answer"] = "Web Admin. [1]"
    review = {"example_id": original["example_id"], "original_record_sha256": records_hash([original]),
              "approved_answer": "Vỏ dài 70 mm. Không có độc. [1]", "approved_for_evaluation": True, "reviewer": "Owner"}
    corrected, log = apply_reference_reviews([original], [review])
    assert original["approved_answer"] == "Web Admin. [1]"
    assert corrected[0]["approved_answer"] == review["approved_answer"]
    assert log[0]["before"] == original["approved_answer"] and log[0]["review"]["reviewer"] == "Owner"
    stale = {**review, "original_record_sha256": "wrong"}
    with pytest.raises(ValueError, match="snapshot"):
        apply_reference_reviews([original], [stale])
    with pytest.raises(ValueError, match="approval"):
        apply_reference_reviews([original], [{**review, "approved_for_evaluation": False}])


def test_context_selection_never_reads_gold_and_keeps_question_and_source_coordinates():
    original = row()
    original["history"] = [{"role": "user", "content": "Cho tôi thông tin về Loài kiểm thử 0."},
        {"role": "assistant", "content": "Câu cũ " * 1000},
        {"role": "user", "content": "Nó có đặc điểm gì?"}]
    packed = pack_context(original, Words(), context=128, answer_budget=32)
    mutated = deepcopy(original)
    mutated.update(approved_answer="Đáp án khác hoàn toàn. [9]", expected_answer="Một đáp án khác", entity_ids=["gold-leak-test"])
    assert input_view(packed) == input_view(pack_context(mutated, Words(), 128, 32))
    assert input_view(packed)["question"] == original["question"]
    assert packed["evidence"] == original["evidence"]
    assert not packed["context_audit"]["gold_used_for_selection"]
    assert len(Words().encode(render_prompt(input_view(packed))).ids) + 32 <= 128
    assert packed["context_audit"]["history_actions"]
    assert any("Loài kiểm thử 0" in t["content"] for t in input_view(packed)["history"] if t["role"] == "user")
    for item in input_view(packed)["evidence"]:
        start, end = item["source_char_span"]
        assert item["content"] == original["evidence"][0]["content"][start:end]
        assert item["source_content_sha256"] == snapshot_hash(original["evidence"][0]["content"])


def test_oversized_user_question_is_not_silently_truncated_or_counted_as_success():
    original = row()
    original["question"] = "Thông tin " * 500
    packed = pack_context(original, Words(), 80, 24)
    assert input_view(packed)["question"] == original["question"]
    assert packed["context_audit"]["overflow"]
    case = {**packed, "expected_refusal": True, "expected_answer": REFUSAL}
    assert not assess(case, REFUSAL)["task_pass"]


def test_chunk_cache_cannot_reuse_another_questions_ranking():
    original = row()
    original["evidence"][0]["content"] += "\nPhân bố ở rừng. Sinh sản vào tháng 5."
    cache = {}
    pack_context(original, Words(), 128, 32, cache)
    changed = deepcopy(original)
    changed["question"] = "Loài kiểm thử 0 sinh sản vào tháng nào?"
    cached = pack_context(changed, Words(), 128, 32, cache)
    fresh = pack_context(changed, Words(), 128, 32)
    assert input_view(cached) == input_view(fresh)


def test_copy_curriculum_does_not_change_full_targets_or_raise_qa_acceptance():
    originals = [row(i) for i in range(4)]
    examples = make_examples(originals, "train")
    direct = next(r for r in examples if r["kind"] == "direct")
    short = next(r for r in examples if r["kind"] == "copy_sentence")
    assert "Không có độc" in direct["approved_answer"]
    assert short["auxiliary_training_task"] and short["original_full_reference"] == direct["approved_answer"]
    assert short["approved_answer"] != direct["approved_answer"]
    only_aux = [{**short, "score": assess(short, short["expected_answer"])}]
    assert metrics(only_aux)["cases"] == 0
    assert encode_source_example(direct, Words(), 512) is not None


def test_component_scores_distinguish_numbers_units_negation_citations_and_review():
    case = next(r for r in make_examples([row(i, "validation") for i in range(3)], "validation") if r["kind"] == "direct")
    correct = assess(case, case["expected_answer"], "eos")
    assert correct["task_pass"] and correct["number_unit_reference_match"]
    assert correct["scientific_factuality"] is None and correct["semantic_completeness"] is None
    wrong = assess(case, "Vỏ dài 170 cm. Có độc. [9]", "token_limit")
    assert not wrong["task_pass"] and not wrong["numeric_reference_match"]
    assert not wrong["number_unit_reference_match"] and not wrong["negation_reference_match"]
    assert not wrong["citation_numbers_valid"]
    assert wrong["intent_reference_proxy"] is None
    assert wrong["finish_reason"] == "token_limit"


def test_conversations_include_multi_turn_intent_switch_and_new_evidence_after_refusal():
    examples = make_examples([row(i, "validation") for i in range(3)], "validation")
    updated = next(r for r in examples if r["kind"] == "updated_evidence")
    assert updated["history"][-1]["content"] == REFUSAL
    assert updated["evidence_update"] == "previously_unavailable_now_provided"
    assert assess(updated, updated["expected_answer"])["task_pass"]
    assert not assess(updated, REFUSAL)["task_pass"]
    multi = next(r for r in examples if r["kind"] == "multi_turn")
    assert len([t for t in multi["history"] if t["role"] == "user"]) >= 3
    switched = next(r for r in examples if r["kind"] == "intent_switch")
    assert switched["previous_section"] != switched["section"]
    assert switched["history"][-1]["content"] == REFUSAL
    assert "Loài kiểm thử" in switched["history"][0]["content"]


def manifest_for_gate():
    return {"source": {"sha256": "checkpoint-A"}, "checkpoint_training_pool_sha256": "pool-A",
        "diagnostic_probe_sha256": "probe-A", "evaluation_freeze_sha256": "freeze-A",
        "scoring_code_sha256": {"code": "code-A"}, "data_audit": {"train": {"records_sha256": "new-train-A"}},
        "diagnostic_probe_audit": {"selected_positive": 24, "selected_negative": 8},
        "evaluation_ready": True, "training_data_ready": True}


def reading_report(passed=24):
    return {"answerable": {"cases": 24, "passed": passed, "rate": passed / 24},
            "refusal": {"cases": 8, "passed": 8, "rate": 1.0}}


def test_failed_raw_diagnostic_cannot_be_rescued_by_controlled_or_guarded_answers():
    manifest = manifest_for_gate()
    raw = reading_report(0)
    raw["controlled_metrics"] = reading_report(24)
    gate = diagnostic_gate(raw, diagnostic_inputs(manifest), True)
    assert not gate["large_training_permitted"]
    with pytest.raises(ValueError, match="blocked"):
        validate_training_gate(gate, manifest)
    passing = diagnostic_gate(reading_report(), diagnostic_inputs(manifest), True)
    validate_training_gate(passing, manifest)
    for field in ("diagnostic_probe_sha256", "checkpoint_training_pool_sha256", "evaluation_freeze_sha256"):
        stale = deepcopy(manifest)
        stale[field] = "changed"
        with pytest.raises(ValueError, match="blocked"):
            validate_training_gate(passing, stale)
    stale = deepcopy(manifest)
    stale["source"]["sha256"] = "checkpoint-B"
    with pytest.raises(ValueError, match="blocked"):
        validate_training_gate(passing, stale)
    assert not diagnostic_gate(reading_report(), diagnostic_inputs(manifest), False)["large_training_permitted"]
    assert not diagnostic_gate(reading_report(), diagnostic_inputs(manifest), True, False)["large_training_permitted"]


def test_diagnostic_rejects_inconsistent_rates_and_changed_probe_counts():
    manifest = manifest_for_gate()
    forged = reading_report(0)
    forged["answerable"]["rate"] = 1.0
    with pytest.raises(ValueError, match="rate does not match"):
        diagnostic_gate(forged, diagnostic_inputs(manifest), True)
    gate = diagnostic_gate(reading_report(), diagnostic_inputs(manifest), True)
    changed = deepcopy(manifest)
    changed["diagnostic_probe_audit"]["selected_positive"] = 25
    with pytest.raises(ValueError, match="counts differ"):
        validate_training_gate(gate, changed)


def test_training_rejects_diagnostic_bundle_before_loading_checkpoint(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    from biodiversity_ai.llm import instruction_training, source_repair_training

    monkeypatch.setattr(source_repair_training, "verify_bundle", lambda root: ({"mode": "diagnostic"}, {}))
    def forbid_load(*args, **kwargs):
        raise AssertionError("A diagnostic bundle must not enter training model loading")
    monkeypatch.setattr(instruction_training, "load_model", forbid_load)
    with pytest.raises(ValueError, match="diagnostic-only"):
        source_repair_training.run(tmp_path, tmp_path / "result", "cpu")


def test_probe_uses_the_actual_training_pool_without_changing_its_prompts_or_targets():
    examples = make_examples([row(i) for i in range(40)], "train")
    selected, audit = select_probe(examples, Words(), 512)
    assert audit["selected_positive"] == 24 and audit["selected_negative"] == 8
    assert not audit["selection_uses_model_answers"]
    originals = {r["example_id"]: r for r in examples}
    for item in selected:
        original = originals[item["example_id"]]
        assert render_prompt(input_view(item)) == render_prompt(input_view(original))
        assert item["approved_answer"] == original["approved_answer"]
        assert item["diagnostic_origin"] == "checkpoint_training_pool"
        assert not item.get("auxiliary_training_task")
    with pytest.raises(ValueError, match="training data"):
        select_probe(make_examples([row(i, "validation") for i in range(3)], "validation"), Words(), 512)


def test_freeze_detects_changed_evaluation_records_and_scoring_code(tmp_path):
    data = {}
    for part in ("train", "development", "confirmation"):
        raw = [row(i, part) for i in range(4)]
        partition = "train" if part == "train" else "validation"
        for item in raw:
            item["partition"] = partition
        data[part] = make_examples(raw, partition)
    audits = {p: donor_audit(rows) for p, rows in data.items()}
    freeze = evaluation_freeze(data, {"complete": True}, audits, "original", "corrections")
    write_json(tmp_path / "evaluation-freeze.json", freeze)
    manifest = {"evaluation_freeze_sha256": file_hash(tmp_path / "evaluation-freeze.json"),
                "scoring_code_sha256": scoring_fingerprint()}
    verify_freeze(tmp_path, manifest, data)
    changed = deepcopy(data)
    changed["confirmation"][0]["expected_answer"] = "Modified after viewing model output"
    with pytest.raises(ValueError, match="Frozen evaluation"):
        verify_freeze(tmp_path, manifest, changed)
    manifest["scoring_code_sha256"] = {"changed": "code"}
    with pytest.raises(ValueError, match="Frozen evaluation"):
        verify_freeze(tmp_path, manifest, data)
