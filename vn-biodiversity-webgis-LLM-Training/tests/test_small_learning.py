from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from biodiversity_ai.llm.evidence_reading import reading_cases, score_reading_answer
from biodiversity_ai.llm.small_learning import diagnostic_conclusion, encode_train, train_update
from biodiversity_ai.llm.small_learning_data import (
    PROTECTED_DEVELOPMENT_SHA256, training_cases, validate_split,
)
from biodiversity_ai.llm.training_data import file_hash, records_hash


def test_sixteen_authored_train_probes_are_disjoint_from_protected_development():
    train, development = training_cases(), reading_cases()
    split = validate_split(train, development)
    assert split["train_cases"] == 16 and split["development_cases"] == 17
    assert split["development_records_sha256"] == PROTECTED_DEVELOPMENT_SHA256
    for row in train:
        assert score_reading_answer(row, row["expected_answer"])["task_pass"]


def test_development_targets_cannot_be_edited_to_make_a_probe_pass():
    development = deepcopy(reading_cases())
    development[0]["expected_answer"] = "Loài này. [1]"
    with pytest.raises(ValueError, match="protected"):
        validate_split(training_cases(), development)


def test_development_cannot_enter_the_training_encoder_or_optimizer():
    with pytest.raises(ValueError, match="Development"):
        encode_train(reading_cases(), None, 512)
    pytest.importorskip("torch")
    with pytest.raises(ValueError, match="only explicit train"):
        train_update(None, None, [{**reading_cases()[0], "labels": [1]}], 0, "cpu", 1, 1)


def test_model_can_learn_on_tiny_native_architecture_with_real_gradient_updates():
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
    torch.set_num_threads(2)
    torch.manual_seed(4)
    model = StacTransformer(TransformerSettings(260, 1, 32, 4, 64, 8, 0.1))
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.01, weight_decay=0)
    rows = [{"partition": "train", "training_permitted": True,
             "input_ids": [10, 11, 12], "labels": [-100, 12, 13]}]
    first = train_update(model, optimizer, rows, 0, "cpu", 1, 5)
    for step in range(40):
        last = train_update(model, optimizer, rows, 0, "cpu", 1, step)
    assert last["training_loss"] < first["training_loss"] / 10
    model.eval()
    with torch.no_grad():
        logits, _ = model(torch.tensor([[10, 11, 12]]))
    assert logits[0, 1].argmax().item() == 12
    assert logits[0, 2].argmax().item() == 13
    assert not model.training  # Dropout disabled, gradients nevertheless worked.


def test_token_weighted_accumulation_matches_full_batch_with_padding():
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
    torch.set_num_threads(2)
    torch.manual_seed(7)
    full = StacTransformer(TransformerSettings(260, 1, 32, 4, 64, 8, 0.1))
    accumulated = deepcopy(full)
    rows = [{"partition": "train", "training_permitted": True,
             "input_ids": [10, 11, 12], "labels": [-100, 12, 13]},
            {"partition": "train", "training_permitted": True,
             "input_ids": [14, 15], "labels": [-100, 16]}]
    train_update(full, torch.optim.SGD(full.parameters(), lr=0.1), rows, 0, "cpu", 2, 9)
    train_update(accumulated, torch.optim.SGD(accumulated.parameters(), lr=0.1), rows, 0, "cpu", 1, 9)
    for a, b in zip(full.parameters(), accumulated.parameters()):
        torch.testing.assert_close(a, b, atol=1e-6, rtol=1e-4)


def test_memorization_is_not_reported_as_generalization():
    learned = [{"exact_target_match": True, "score": {"task_pass": True}}] * 16
    failed = [{"exact_target_match": False, "score": {"task_pass": False}}] * 16
    dev_failed = [{"score": {"task_pass": False}}] * 17
    dev_passed = [{"score": {"task_pass": True}}] * 17
    assert diagnostic_conclusion(learned, dev_failed)[0] == "memorized_but_limited_transfer"
    assert diagnostic_conclusion(failed, dev_passed)[0] == "memorization_not_established"
    assert diagnostic_conclusion(learned, dev_passed)[0] == "memorized_and_passed_development_probes"


def test_generated_kaggle_cell_uses_one_self_contained_input():
    path = Path(__file__).parents[1] / "scripts/prepare_small_learning_bundle.py"
    spec = importlib.util.spec_from_file_location("small_learning_builder_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    compile(module.KAGGLE_CELL, "kaggle-cell", "exec")
    assert "small-learning-manifest.json" in module.KAGGLE_CELL
    assert "biodiversity_ai.llm.small_learning" in module.KAGGLE_CELL
    assert "--research-directory" not in module.KAGGLE_CELL
    assert "fresh_training" not in module.KAGGLE_CELL


def test_runner_saves_before_development_and_never_optimizes_development(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm import instruction_training as native
    from biodiversity_ai.llm import small_learning as module
    root, output = tmp_path / "input", tmp_path / "result"
    (root / "checkpoint").mkdir(parents=True)
    (root / "checkpoint/source.pt").write_bytes(b"preserved source")
    (root / "tokenizer.json").write_text("{}")
    (root / "transformer.json").write_text("{}")
    train, development = training_cases(), reading_cases()
    manifest = {"seed": 2, "source_checkpoint_sha256": file_hash(root / "checkpoint/source.pt"),
                "split": validate_split(train, development),
                "budget": {"max_steps": 1, "evaluate_every": 1, "batch_size": 4,
                           "learning_rate": 0.001, "max_new_tokens": 64}}
    events = []
    class FakeModel(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.output = torch.nn.Linear(4, 32, bias=False)
            self.config = SimpleNamespace(context_length=512)
    model = FakeModel()
    monkeypatch.setattr(module, "verify_bundle", lambda root: (manifest, train, development))
    monkeypatch.setattr(native, "load_model", lambda *args: (model, SimpleNamespace(token_to_id=lambda s: 0),
                                                             {"manifest": {"prompt_version": "fixture"}}))
    monkeypatch.setattr(module, "encode_train", lambda rows, *args: rows)
    monkeypatch.setattr(native, "evaluate_loss", lambda *args: 5.0)
    def update(model, optimizer, rows, *args):
        assert rows == train
        events.append("train_update")
        with torch.no_grad():
            model.output.weight.add_(0.01)
        return {"training_loss": 1.0, "supervised_tokens": 16, "gradient_norm": 0.5}
    monkeypatch.setattr(module, "train_update", update)
    def measure(model, tokenizer, rows, *args):
        if rows is development:
            assert "checkpoint_saved" in events
            events.append("development_measured")
        else:
            assert rows is train
            events.append("train_measured")
        return [{**r, "answer": r["expected_answer"], "exact_target_match": True,
                 "score": {"task_pass": True}} for r in rows]
    monkeypatch.setattr(module, "measure", measure)
    original_save = native.atomic_save
    def save(payload, path):
        original_save(payload, path)
        events.append("checkpoint_saved")
    monkeypatch.setattr(native, "atomic_save", save)
    module.run(root.resolve(), output.resolve(), "cpu")
    assert events.index("checkpoint_saved") < events.index("development_measured")
    assert events.count("development_measured") == 1
    result = json.loads((output / "diagnostic-summary.json").read_text(encoding="utf-8"))
    assert result["original_checkpoint_preserved"]
    assert result["release_ready"] is False
    assert records_hash(development) == PROTECTED_DEVELOPMENT_SHA256
