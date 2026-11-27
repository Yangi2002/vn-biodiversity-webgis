from copy import deepcopy
from types import SimpleNamespace

import pytest

from biodiversity_ai.llm.instruction_data import REFUSAL, render_prompt
from biodiversity_ai.llm.source_context import input_view, pack_context
from biodiversity_ai.llm.value_standard_tuning import (
    STANDARD_SHA256, attach_contrastive, eligible, encode_training, presented_support, regression_free, stratified_probe,
)


def report(answer=0, conversation=0, refusal=8, repeated=0, sources=0):
    return {"answerable": {"cases": 24, "passed": answer},
            "conversation": {"cases": 14, "passed": conversation},
            "refusal": {"cases": 8, "passed": refusal},
            "repeated": repeated, "supported_answers": sources, "valid_citation_answers": sources,
            "presented_supported_answers": sources, "presented_answerable_passed": answer,
            "presented_conversation_passed": conversation}


def evaluation(item):
    return {part: {arm: deepcopy(item) for arm in ("raw", "controlled")} for part in ("real", "replay")}


def test_refusal_or_decoding_alone_cannot_replace_the_standard():
    baseline = evaluation(report(refusal=6))
    refusal_gain = evaluation(report(refusal=8))
    assert not eligible(refusal_gain, baseline, baseline)
    good = evaluation(report(answer=4, conversation=2, refusal=6, sources=4))
    assert eligible(good, baseline, baseline)
    assert not eligible(good, baseline, good)
    regression = deepcopy(good)
    regression["replay"]["raw"]["answerable"]["passed"] = 0
    reference = evaluation(report(answer=1, conversation=1, refusal=6, sources=1))
    assert not eligible(regression, reference, reference)
    assert not regression_free(report(answer=4, conversation=2, repeated=1), report())
    parent = report()
    parent["by_kind"] = {"followup": {"cases": 2, "passed": 1}}
    shifted = report(answer=4, conversation=2, sources=4)
    shifted["by_kind"] = {"followup": {"cases": 2, "passed": 0}}
    assert not regression_free(shifted, parent)


def test_probe_does_not_collapse_to_alphabetically_first_refusals():
    rows = [{"example_id": f"{kind}-{i}", "parent_example_id": f"parent-{kind}-{i}",
             "section": "description", "kind": kind} for kind in ("ambiguous", "direct", "followup", "no_evidence") for i in range(20)]
    selected = stratified_probe(rows, 16)
    assert {r["kind"] for r in selected} == {"ambiguous", "direct", "followup", "no_evidence"}
    assert stratified_probe(list(reversed(rows)), 16) == selected
    assert len({r["parent_example_id"] for r in selected}) == 16


class Words:
    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(ids=list(range(len(text.split()))))


def test_prompt_policy_survives_source_packing_without_touching_legacy_prompt():
    row = {"question": "Loài A phân bố ở đâu?", "history": [], "evidence": [], "approved_answer": REFUSAL,
           "should_abstain": True, "prompt_policy": "value-source-v1"}
    original = {k: v for k, v in row.items() if k != "prompt_policy"}
    old = render_prompt(original)
    packed = pack_context(row, Words(), 512, 160)
    assert input_view(packed)["prompt_policy"] == "value-source-v1"
    assert "Không tự tạo URL, không lặp" in render_prompt(input_view(packed))
    assert render_prompt(original) == old
    with pytest.raises(ValueError, match="Unknown"):
        render_prompt({**row, "prompt_policy": "unregistered"})


def test_repetition_loss_masks_prompt_and_never_penalizes_gold_repeats():
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm.stac_transformer import StacTransformer
    # At position 7, 1-2-3 can continue the previously seen 1-2-3-4.
    labels = torch.tensor([[-100, 1, 2, 3, 4, 1, 2, 3, 5]])
    logits = torch.zeros(1, 9, 8, requires_grad=True)
    weights = (labels != -100).float()
    loss, parts = StacTransformer.evidence_objective(logits, labels, weights, torch.zeros_like(labels))
    assert parts["repeat_candidates"] == 1 and parts["repeat_unlikelihood"] > 0
    loss.backward()
    assert torch.isfinite(logits.grad).all() and (logits.grad[0, 0] == 0).all()
    gold_repeat = labels.clone()
    gold_repeat[0, -1] = 4
    _, allowed = StacTransformer.evidence_objective(logits.detach(), gold_repeat, weights, torch.zeros_like(labels))
    assert allowed["repeat_candidates"] == 0


def test_contrastive_pairs_reject_evaluation_rows_before_tokenization():
    with pytest.raises(ValueError, match="permitted training"):
        attach_contrastive([{"partition": "validation", "training_permitted": False}], [], None, 512)


def test_contrastive_inputs_change_only_sources_and_are_not_positive_sft_targets():
    class Characters:
        def encode(self, text, add_special_tokens=False):
            return SimpleNamespace(ids=[ord(c) % 256 for c in text], offsets=[(i, i + 1) for i in range(len(text))])
        def token_to_id(self, name):
            return 1
    rows = []
    for i in range(3):
        name = f"Loài {chr(65 + i)}"
        claim = f"Vỏ dài {10 + i} mm."
        rows.append({"example_id": f"train-{i}", "partition": "train", "training_permitted": True,
            "entity_ids": [name], "section": "identification", "kind": "direct", "expected_refusal": False,
            "question": f"Đặc điểm của {name}?", "approved_answer": claim + " [1]",
            "evidence": [{"number": 1, "document_id": f"doc-{i}", "entity_id": name,
                          "title": name + " - identification", "content": claim,
                          "source_url": f"https://example.org/{i}"}]})
    tokenizer = Characters()
    encoded = [encode_training(row, tokenizer, 512) for row in rows]
    originals = deepcopy(encoded)
    assert attach_contrastive(rows, encoded, tokenizer, 512) == len(rows)
    for row, item, original in zip(rows, encoded, originals):
        negative = item["contrastive_input"]
        assert negative["question"] == row["question"]
        assert negative["approved_answer"] == row["approved_answer"]
        assert negative["evidence"][0]["document_id"] != row["evidence"][0]["document_id"]
        assert {k: v for k, v in item.items() if k != "contrastive_input"} == original


def test_standard_is_the_original_value_latest_not_repair_or_best():
    assert STANDARD_SHA256 == "22439c43c6b7ce5898ad988272ded9ca557304334fb345b31bce0478167303f7"


def test_raw_gain_cannot_replace_standard_when_presentation_blocks_the_answer():
    baseline = evaluation(report())
    candidate = evaluation(report(answer=4, conversation=2, sources=4))
    for arm in ("raw", "controlled"):
        candidate["real"][arm].update(presented_supported_answers=0,
            presented_answerable_passed=0, presented_conversation_passed=0)
    assert not eligible(candidate, baseline, baseline)
    check = {"task_pass": True, "source_extract_verified": True}
    row = {"expected_refusal": False}
    blocked = {"accepted": False, "answer": REFUSAL, "sources": []}
    assert presented_support(row, "Vỏ dài 10 mm. [1]", check, blocked) == {
        "presented_supported": False, "presented_task_pass": False}
    accepted = {"accepted": True, "answer": "Vỏ dài 10 mm. [1]", "sources": [{"url": "https://example.org/1"}]}
    assert presented_support(row, accepted["answer"], check, accepted)["presented_task_pass"]
    assert not presented_support(row, REFUSAL, check, {"accepted": True, "answer": REFUSAL, "sources": []})["presented_supported"]


def test_generated_repeat_negatives_preserve_authored_repetition():
    from biodiversity_ai.llm.generated_repeat_training import repeated_candidates
    generated = [2, 3, 4, 5] * 5
    original = list(generated)
    negatives = repeated_candidates(generated, [8, 9])
    assert negatives and len(negatives) <= 8
    assert all(index >= 11 and token == generated[index] for index, token in negatives)
    assert repeated_candidates(generated, generated) == []
    assert repeated_candidates([2, 3, 4, 5], [8, 9]) == []
    assert generated == original


def test_free_running_negative_loss_has_gradients_and_rejects_heldout():
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm.generated_repeat_training import generated_repeat_loss
    class FakeModel(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.values = torch.nn.Parameter(torch.zeros(16))
            self.config = SimpleNamespace(context_length=128)
        def forward_cached(self, x, cache=None):
            step = 0 if cache is None else cache
            values = torch.zeros(1, x.shape[1], 16)
            values[0, -1, (2, 3, 4, 5)[step % 4]] = 10
            return values, step + 1
        def forward(self, x):
            return self.values.expand(1, x.shape[1], -1), None
    class FakeTokenizer:
        def encode(self, text, add_special_tokens=False):
            return SimpleNamespace(ids=[1, 1, 1])
        def token_to_id(self, text):
            return 15
        def decode(self, ids, skip_special_tokens=True):
            return " ".join(str(token) for token in ids)
    model = FakeModel()
    row = {"example_id": "train-loop", "partition": "train", "training_permitted": True,
           "question": "Mô tả loài mẫu", "evidence": [], "approved_answer": "Câu đúng."}
    loss, audit = generated_repeat_loss(model, FakeTokenizer(), row, 32)
    assert audit["repeat_candidates"] > 0 and audit["generated_text_is_positive_target"] is False
    assert model.training and loss is not None
    loss.backward()
    assert model.values.grad is not None and torch.isfinite(model.values.grad).all()
    assert model.values.grad.abs().sum() > 0
    with pytest.raises(ValueError, match="TRAIN only"):
        generated_repeat_loss(model, FakeTokenizer(), {**row, "partition": "validation", "training_permitted": False}, 32)
