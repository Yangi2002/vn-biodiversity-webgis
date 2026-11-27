from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile
import hashlib

import pytest

from biodiversity_ai.llm.evidence_curriculum_data import make_partition, score_answer, validate_partitions
from biodiversity_ai.llm.evidence_curriculum_revision import (
    index_train_pairs, per_example_nll, value_balanced_batch, weighted_wrong_targets,
)
from biodiversity_ai.llm.evidence_value_focus import (
    VERSION, batch_weights, encode_focused, focused_loss, has_pair_gain, short_train_examples,
)
from biodiversity_ai.llm.instruction_data import REFUSAL, render_prompt
from biodiversity_ai.llm.training_data import records_hash


class OffsetTokenizer:
    def token_to_id(self, token):
        return 2 if token == "<eos>" else None

    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(ids=[ord(c) + 10 for c in text], offsets=[(i, i + 1) for i in range(len(text))])


def fact_row(answer="Vỏ dài 310 mm. [2]", spans=None):
    return {"example_id": "focus-test", "question": "Loài thử có đặc điểm nhận dạng như thế nào?",
            "evidence": [{"number": 2, "title": "Loài thử - identification", "content": "Vỏ dài 310 mm."}],
            "history": [], "approved_answer": answer, "expected_refusal": False,
            "required_spans": spans if spans is not None else ["310 mm"]}


def test_weights_align_after_exactly_one_shift_and_do_not_weight_prompt_or_eos():
    tokenizer = OffsetTokenizer()
    row = fact_row()
    encoded = encode_focused(row, tokenizer, 4096)
    start = len(tokenizer.encode(render_prompt(row)).ids) - 1
    answer = " " + row["approved_answer"]
    value_start = answer.index("310 mm")
    citation_start = answer.index("[2]")
    assert all(w == 0 for w in encoded["loss_weights"][:start])
    for i in range(len(answer)):
        expected = 4 if value_start <= i < value_start + len("310 mm") else 2 if citation_start <= i < citation_start + 3 else 1
        assert encoded["loss_weights"][start + i] == expected
    assert encoded["labels"][-1] == 2
    assert encoded["loss_weights"][-1] == 1


def test_unicode_place_offsets_with_actual_bytelevel_tokenizer():
    tokenizers = pytest.importorskip("tokenizers")
    tokenizer = tokenizers.ByteLevelBPETokenizer()
    tokenizer.train_from_iterator(["Ghi nhận tại Đắk Lắk. [2]", "Đặc điểm nhận dạng của loài thử"],
                                  vocab_size=300, special_tokens=["<eos>"])
    row = fact_row("Ghi nhận tại Đắk Lắk. [2]", ["Đắk Lắk"])
    encoded = encode_focused(row, tokenizer, 4096)
    assert 4 in encoded["loss_weights"]
    assert 2 in encoded["loss_weights"]
    assert encoded["loss_weights"][-1] == 1


def test_refusal_remains_supervised_without_artificial_value_weights():
    row = fact_row(REFUSAL, [])
    row["expected_refusal"] = True
    encoded = encode_focused(row, OffsetTokenizer(), 4096)
    assert set(encoded["loss_weights"]) == {0, 1}
    with pytest.raises(ValueError, match="Required fact absent"):
        encode_focused(fact_row(spans=["9999 mm"]), OffsetTokenizer(), 4096)


def test_short_exercises_are_owned_train_only_and_leave_evaluation_unchanged():
    base = {part: make_partition(part, 2) for part in ("train", "validation", "assessment")}
    original = deepcopy(base)
    added = short_train_examples(2)
    assert len(added) == 16 and added == short_train_examples(2)
    assert all(r["partition"] == "train" and r["training_permitted"] for r in added)
    assert all(r["training_origin"] == VERSION and r["human_scientific_review"] is False for r in added)
    assert all(score_answer(r, r["expected_answer"])["task_pass"] for r in added)
    base["train"] = [*base["train"], *added]
    validate_partitions(base)
    assert records_hash(base["validation"]) == records_hash(original["validation"])
    assert records_hash(base["assessment"]) == records_hash(original["assessment"])
    assert original["train"] == base["train"][:len(original["train"])]


def test_short_and_standard_pairs_mix_without_dropping_conversation():
    rows = make_partition("train", 2) + short_train_examples(2)
    pairs = index_train_pairs(rows)
    for step in (1, 201):
        batch = value_balanced_batch(rows, pairs, step, 3407)
        complete = [key for key, pair in pairs.items() if all(r["example_id"] in {b["example_id"] for b in batch} for r in pair)]
        value_pairs = sum(all(r.get("training_origin") == VERSION for r in pairs[key]) for key in complete)
        assert len(complete) == 2
        assert value_pairs == (2 if step == 1 else 1)
        if step == 1:
            assert all(r["kind"] == "direct" for key in complete for r in pairs[key])
        assert sum(r["kind"] in ("followup", "history_switch", "explicit_switch", "updated_evidence") for r in batch) >= 2
        assert sum(r["expected_refusal"] for r in batch) == 1


def test_wrong_value_weights_follow_the_wrong_target_not_the_correct_answer():
    rows = make_partition("train", 2) + short_train_examples(2)
    pairs = index_train_pairs(rows)
    batch = value_balanced_batch(rows, pairs, 1, 3407)
    config = {"value_weight": 4.0, "citation_weight": 2.0}
    positions, negatives = weighted_wrong_targets(batch, pairs, OffsetTokenizer(), 4096, config)
    assert len(positions) >= 4
    for position, negative in zip(positions, negatives):
        row = batch[position]
        other = next(r for r in pairs[row["pair_id"]] if r["example_id"] != row["example_id"])
        assert negative["approved_answer"] == other["expected_answer"]
        assert negative["required_spans"] == other["required_spans"]
        assert not score_answer(row, negative["approved_answer"])["task_pass"]
        assert max(negative["loss_weights"]) == 4


def test_value_error_gets_larger_gradient_than_equally_wrong_boilerplate():
    torch = pytest.importorskip("torch")
    logits = torch.zeros((1, 3, 2), requires_grad=True)
    labels = torch.tensor([[-100, 0, 0]])
    weights = torch.tensor([[0., 1., 4.]])
    focused_loss(logits, labels, weights).backward()
    assert logits.grad[0, 0].abs().sum().item() == 0
    torch.testing.assert_close(logits.grad[0, 2], 4 * logits.grad[0, 1])


def test_one_lucky_value_does_not_count_as_learning_to_read_changed_evidence():
    rows = [r for r in make_partition("validation", 2) if r.get("pair_id")][:2]
    assert rows[0]["pair_id"] == rows[1]["pair_id"]
    baseline = [{**r, "score": {"task_pass": False}} for r in rows]
    one = [{**r, "score": {"task_pass": i == 0}} for i, r in enumerate(rows)]
    both = [{**r, "score": {"task_pass": True}} for r in rows]
    assert not has_pair_gain(one, baseline)
    assert has_pair_gain(both, baseline)


def test_padding_weights_and_unweighted_equivalence():
    torch = pytest.importorskip("torch")
    labels = torch.tensor([[-100, 0, 1], [-100, 1, -100]])
    rows = [{"labels": [-100, 0, 1], "loss_weights": [0, 1, 1]},
            {"labels": [-100, 1], "loss_weights": [0, 1]}]
    weights = batch_weights(rows, labels)
    assert weights[1, 2].item() == 0
    logits = torch.randn(2, 3, 3)
    torch.testing.assert_close(focused_loss(logits, labels, weights, per_example=True), per_example_nll(logits, labels))
    bad = weights.clone()
    bad[0, 0] = 4
    with pytest.raises(ValueError, match="Prompt/padding"):
        focused_loss(logits, labels, bad)


def test_value_preflight_adds_only_train_examples_and_preserves_baseline_hashes(tmp_path, monkeypatch):
    import tokenizers
    monkeypatch.setattr(tokenizers, "Tokenizer", SimpleNamespace(from_str=lambda text: OffsetTokenizer()))
    data = {part: make_partition(part, 2) for part in ("train", "validation", "assessment")}
    audit = validate_partitions(data)
    digest = lambda b: hashlib.sha256(b).hexdigest()
    weights = b"standard checkpoint"
    files = {"best.pt": weights, "transformer.json": json.dumps({"generator": {"context_length": 4096}}).encode(),
             "tokenizer.json": b"{}", "curriculum-summary.json": json.dumps({"candidate_sha256": digest(weights), "best_step": 400}).encode(),
             "input-manifest.json": json.dumps({"run_type": "evidence_curriculum_sft_v1", "seed": 3407, "data_audit": audit}).encode()}
    source = tmp_path / "standard.zip"
    with ZipFile(source, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr("checksums.json", json.dumps({name: digest(content) for name, content in files.items()}))
    path = Path(__file__).parents[1] / "scripts/prepare_evidence_curriculum_revision.py"
    spec = importlib.util.spec_from_file_location("value_sft_builder_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    report, rebuilt, _ = module.review_source(source, value_groups=2)
    assert report["baseline_data_audit"] == audit
    assert report["data_audit"]["partitions"]["train"]["rows"] == 64
    assert report["augmentation_audit"]["rows"] == 16
    assert rebuilt["validation"] == data["validation"] and rebuilt["assessment"] == data["assessment"]
    assert report["training_executed"] is False
    cell = module.kaggle_cell(True)
    compile(cell, "value-kaggle-cell", "exec")
    assert "evidence-value-sft-manifest.json" in cell
    assert "evidence-curriculum-revision-manifest.json" not in cell
