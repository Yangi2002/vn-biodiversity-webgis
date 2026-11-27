from collections import Counter
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from biodiversity_ai.llm.evidence_curriculum_data import make_partition, score_answer, validate_partitions
from biodiversity_ai.llm.evidence_curriculum_revision import (
    CONVERSATION_KINDS, balanced_batch, eligible_revision, index_train_pairs,
    margin_loss, per_example_nll, rank_revision, wrong_targets,
)
from biodiversity_ai.llm.instruction_data import encode_example


def predictions(answerable_pass=0, refusal_pass=8):
    rows = make_partition("validation", 2)
    answerable, refusal = 0, 0
    results = []
    for row in rows:
        if row["expected_refusal"]:
            passed = refusal < refusal_pass
            refusal += 1
        else:
            passed = answerable < answerable_pass
            answerable += 1
        results.append({**row, "score": {"task_pass": passed}})
    return results


def test_refusal_only_or_early_candidates_cannot_replace_standard_baseline():
    baseline = predictions()
    exposure = {kind: 1 for kind in CONVERSATION_KINDS}
    assert not eligible_revision(predictions(), baseline, 600, 200, exposure)
    assert not eligible_revision(predictions(1), baseline, 50, 200, exposure)
    assert eligible_revision(predictions(1), baseline, 200, 200, exposure)
    assert not eligible_revision(predictions(1, 7), baseline, 600, 200, exposure)
    exposure["history_switch"] = 0
    assert not eligible_revision(predictions(1), baseline, 600, 200, exposure)


def test_answerable_improvement_is_ranked_before_refusal_and_loss():
    assert rank_revision(predictions(1, 8), 3.0) > rank_revision(predictions(0, 8), 0.01)
    with pytest.raises(ValueError, match="Non-finite"):
        rank_revision(predictions(), float("inf"))


def test_balanced_batches_include_both_variants_and_early_conversation():
    train = make_partition("train", 2)
    pairs = index_train_pairs(train)
    exposure = Counter()
    for step in range(1, 5):
        batch = balanced_batch(train, pairs, step, 3407)
        assert len(batch) == 8
        assert len({r["example_id"] for r in batch}) == 8
        counts = Counter(r["pair_id"] for r in batch if r.get("pair_id"))
        assert sum(n == 2 for n in counts.values()) >= 2
        assert sum(r["expected_refusal"] for r in batch) == 1
        assert sum(r["kind"] in CONVERSATION_KINDS for r in batch) >= 2
        exposure.update(r["kind"] for r in batch)
        assert batch == balanced_batch(train, pairs, step, 3407)
    assert all(exposure[k] > 0 for k in CONVERSATION_KINDS)


def test_assessment_cannot_enter_pair_training():
    with pytest.raises(ValueError, match="train records"):
        index_train_pairs(make_partition("assessment", 2))
    train = make_partition("train", 2)
    with pytest.raises(ValueError, match="permitted"):
        balanced_batch(make_partition("validation", 2), index_train_pairs(train), 1, 1)
    broken = deepcopy(train)
    del broken[0]
    with pytest.raises(ValueError, match="two-example"):
        index_train_pairs(broken)


class CharacterTokenizer:
    def token_to_id(self, token):
        return 2 if token == "<eos>" else None

    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(ids=[ord(c) + 10 for c in text])


def test_counter_targets_change_answer_only_and_are_supervised_in_the_correct_direction():
    train = make_partition("train", 2)
    pairs = index_train_pairs(train)
    batch = balanced_batch(train, pairs, 1, 3407)
    positions, negatives = wrong_targets(batch, pairs, CharacterTokenizer(), 4096)
    assert len(positions) >= 4
    for position, negative in zip(positions, negatives):
        row = batch[position]
        other = next(r for r in pairs[row["pair_id"]] if r["example_id"] != row["example_id"])
        assert not score_answer(row, other["expected_answer"])["task_pass"]
        expected = encode_example({**row, "approved_answer": other["expected_answer"]}, CharacterTokenizer(), 4096)
        assert negative == expected


def test_margin_loss_penalizes_wrong_target_preference():
    torch = pytest.importorskip("torch")
    correct = torch.tensor([1.0], requires_grad=True)
    wrong = torch.tensor([1.0], requires_grad=True)
    loss = margin_loss(correct, wrong, 0.3)
    loss.backward()
    assert float(loss.detach()) == pytest.approx(0.3)
    assert float(correct.grad) > 0  # Gradient descent lowers correct NLL.
    assert float(wrong.grad) < 0  # Gradient descent raises wrong-target NLL.
    assert float(margin_loss(torch.tensor([0.1]), torch.tensor([0.9]), 0.3)) == 0


def test_per_example_likelihood_ignores_prompt_and_padding_labels():
    torch = pytest.importorskip("torch")
    import torch.nn.functional as F
    logits = torch.tensor([[[1., 2., 3.], [3., 2., 1.], [2., 3., 1.]],
                           [[9., 1., 0.], [0., 1., 9.], [0., 3., 1.]]])
    labels = torch.tensor([[-100, 0, 1], [-100, -100, 1]])
    losses = per_example_nll(logits, labels)
    torch.testing.assert_close(losses[0], F.cross_entropy(logits[0, 1:], torch.tensor([0, 1])))
    torch.testing.assert_close(losses[1], F.cross_entropy(logits[1, 2:], torch.tensor([1])))


def load_builder():
    path = Path(__file__).parents[1] / "scripts/prepare_evidence_curriculum_revision.py"
    spec = importlib.util.spec_from_file_location("curriculum_revision_builder_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_builder_reconstructs_exact_standard_data_and_binds_its_selected_checkpoint(tmp_path, monkeypatch):
    import tokenizers
    monkeypatch.setattr(tokenizers, "Tokenizer", SimpleNamespace(from_str=lambda text: CharacterTokenizer()))
    data = {part: make_partition(part, 2) for part in ("train", "validation", "assessment")}
    weights = b"preserved standard checkpoint"
    digest = lambda b: hashlib.sha256(b).hexdigest()
    files = {"best.pt": weights,
             "transformer.json": json.dumps({"generator": {"context_length": 4096}}).encode(),
             "tokenizer.json": b"{}",
             "curriculum-summary.json": json.dumps({"candidate_sha256": digest(weights), "best_step": 400, "final": {}}).encode(),
             "input-manifest.json": json.dumps({"run_type": "evidence_curriculum_sft_v1", "seed": 3407,
                                                 "data_audit": validate_partitions(data)}).encode()}
    archive_path = tmp_path / "standard.zip"
    with ZipFile(archive_path, "w") as archive:
        for name, value in files.items():
            archive.writestr(name, value)
        archive.writestr("checksums.json", json.dumps({name: digest(value) for name, value in files.items()}))
    module = load_builder()
    report, rebuilt, summary = module.review_source(archive_path)
    assert rebuilt == data
    assert report["source_checkpoint_sha256"] == digest(weights)
    assert report["standard_data_preserved"]
    assert report["assessment_was_previously_exposed"]
    assert report["training_executed"] is False
    assert summary["best_step"] == 400


def test_revision_cell_uses_its_own_marker_and_keeps_environment_local():
    import ast
    code = load_builder().KAGGLE_CELL
    tree = ast.parse(code)
    assert "evidence-curriculum-revision-manifest.json" in code
    assert "biodiversity_ai.llm.evidence_curriculum_revision" in code
    assert "--research-directory" not in code
    assert not any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "environment" for t in n.targets)
                   for n in tree.body)
