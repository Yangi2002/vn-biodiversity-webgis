from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from biodiversity_ai.llm.evidence_policy import resolve_from_names
from biodiversity_ai.llm.grounded_sources import source_response
from biodiversity_ai.llm.value_learning import probe_batch, teacher_forced_diagnostics, gradient_diagnostics, reading_curriculum, training_phase, stage_learned
from biodiversity_ai.llm.value_standard_tuning import encode_training


def test_actual_encoder_keeps_permissions_for_the_sampler():
    class Characters:
        def encode(self, text, add_special_tokens=False):
            return SimpleNamespace(ids=[ord(c) + 10 for c in text], offsets=[(i, i + 1) for i in range(len(text))])
        def token_to_id(self, name):
            return 1 if name == "<eos>" else 0
    view = {"question": "Vả phân bố ở đâu?", "evidence": [], "history": []}
    row = {**view, "model_input": view, "example_id": "train-permission", "partition": "train",
           "training_permitted": True, "expected_refusal": True, "approved_answer": "Không đủ thông tin."}
    encoded = encode_training(row, Characters(), 4096)
    assert encoded["partition"] == "train" and encoded["training_permitted"] is True
    assert probe_batch([encoded], 1) == [encoded] * 8
    heldout = encode_training({**row, "partition": "validation", "training_permitted": False}, Characters(), 4096)
    with pytest.raises(ValueError, match="TRAIN"):
        probe_batch([heldout], 1)


@pytest.mark.parametrize("name", ["Dà", "Nụ", "Vả"])
def test_explicit_short_names_work_without_matching_words_in_the_requested_facet(name):
    source = {"number": 1, "document_id": "plant", "title": name + " - distribution",
              "content": "Ghi nhận tại Huế.", "source_url": "https://example.org/plant"}
    assert source_response("Ghi nhận tại Huế. [1]", [source], name + " phân bố ở đâu?")["accepted"]
    history = [{"role": "user", "content": f"Chuyển sang {name}."}]
    assert source_response("Ghi nhận tại Huế. [1]", [source], "Nó phân bố ở đâu?", history)["accepted"]
    assert resolve_from_names("Loài này có công dụng gì?", [], [("Công", "peacock")]) == []
    assert resolve_from_names("Loài này phân bố ở đâu?", [], [(name, "plant")]) == []


def test_explicit_unknown_switch_cannot_fall_back_to_the_previous_species():
    history = [{"role": "user", "content": "Cho tôi thông tin về Sóc bay."},
               {"role": "user", "content": "Chuyển sang Vả."}]
    assert resolve_from_names("Nó phân bố ở đâu?", history, [("Sóc bay", "squirrel")]) == []
    assert resolve_from_names("Vả phân bố ở đâu?", history, [("Sóc bay", "squirrel")]) == []


def test_probe_visits_every_example_before_repeat_and_gives_equal_exposure():
    rows = [{"example_id": str(i), "partition": "train", "training_permitted": True} for i in range(32)]
    original = deepcopy(rows)
    batches = [probe_batch(rows, step) for step in range(1, 65)]
    for start in range(0, 64, 4):
        assert len({r["example_id"] for b in batches[start:start + 4] for r in b}) == 32
    counts = Counter(r["example_id"] for batch in batches for r in batch)
    assert set(counts.values()) == {16}
    assert rows == original
    assert batches[0] == probe_batch(rows, 1)
    with pytest.raises(ValueError, match="TRAIN"):
        probe_batch([{**rows[0], "partition": "validation"}], 1)


def test_teacher_forced_measurement_excludes_prompt_and_padding_and_tracks_eos():
    torch = pytest.importorskip("torch")
    class FixedModel(torch.nn.Module):
        def forward(self, x):
            values = torch.zeros(1, x.shape[1], 8)
            values[0, 0, 7] = 10  # prompt prediction must never affect counts
            values[0, 1, 3] = 10  # first answer token is correct
            values[0, 2, 4] = 10  # EOS should have been 1
            return values, None
    model = FixedModel().train()
    rows = [{"example_id": "train-only", "expected_refusal": False,
             "input_ids": [2, 2, 3], "labels": [-100, 3, 1]}]
    tokenizer = SimpleNamespace(token_to_id=lambda token: 1)
    result = teacher_forced_diagnostics(model, tokenizer, rows, 0, torch.device("cpu"))
    assert model.training
    assert result["not_free_generation_accuracy"]
    assert result["answerable"]["token_accuracy"] == 0.5
    assert result["rows"][0]["first_wrong_answer_token"] == 1
    assert result["answerable"]["first_token_correct"] == 1
    assert result["answerable"]["eos_correct"] == 0


def test_disconnected_gradients_are_reported_before_another_update():
    torch = pytest.importorskip("torch")
    model = torch.nn.Linear(2, 2)
    model(torch.ones(1, 2)).sum().backward()
    assert all(value > 0 for value in gradient_diagnostics(model).values())
    model.bias.grad = None
    with pytest.raises(ValueError, match="disconnected.*bias"):
        gradient_diagnostics(model)


def test_failed_curriculum_exports_ai05_comparison_without_replacing_standard(tmp_path, monkeypatch):
    """Exercise the runner's failure branch with tiny CPU weights when tests run."""
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm import instruction_training, value_standard_tuning as runner
    from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings

    settings = TransformerSettings(vocab_size=16, layers=1, hidden_size=4, attention_heads=1,
                                   intermediate_size=8, context_length=16, dropout=0)
    model = StacTransformer(settings)
    initial = deepcopy(model.state_dict())
    root, output = tmp_path / "input", tmp_path / "output"
    (root / "checkpoint").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "src").mkdir()
    torch.save({"model": initial, "step": 0}, root / "checkpoint/standard.pt")
    for name in ("tokenizer.json", "transformer.json", "comparison-freeze.json"):
        (root / name).write_text("{}")
    budget = {"max_steps": 1, "warmup_steps": 1, "evaluate_every": 100, "micro_batch": 2,
              "learning_rate": 1e-5, "warmup_learning_rate": 5e-5, "max_new_tokens": 4,
              "warmup_objective": "per_example_answer_ce_only", "generated_repeat_every": 8}
    rows = [{"example_id": str(i), "partition": "train", "training_permitted": True,
             "expected_refusal": bool(i), "question": "fixture", "approved_answer": "fixture"} for i in range(2)]
    manifest = {"budget": budget, "seed": 3407, "reference_coverage": {}}
    data = {"train_probe": rows, "train": rows, "replay_train": rows,
            "development": rows, "replay_development": rows}
    monkeypatch.setattr(runner, "verify", lambda root: (manifest, data))
    tokenizer = SimpleNamespace(token_to_id=lambda name: 1 if name == "<eos>" else 0)
    def load(*args):
        instance = StacTransformer(settings)
        instance.load_state_dict(initial)
        return instance, tokenizer, {"step": 0}
    monkeypatch.setattr(instruction_training, "load_model", load)
    monkeypatch.setattr(runner, "validate_cache", lambda *args: {"test_fixture": True})
    monkeypatch.setattr(runner, "encode_training", lambda row, *args: {
        **row, "input_ids": [2, 3], "labels": [3, 1], "loss_weights": [1, 1]})
    measured = []
    def evaluate(model, tokenizer, rows, path, digest, budget):
        measured.append(path.name)
        return {arm: {"answerable": {"passed": 0, "cases": 1, "rate": 0},
                      "conversation": {"passed": 0, "cases": 1, "rate": 0},
                      "refusal": {"passed": 0, "cases": 1, "rate": 0},
                      "repeated": 0, "valid_citation_answers": 0, "supported_answers": 0}
                for arm in ("raw", "controlled")}
    monkeypatch.setattr(runner, "evaluate", evaluate)
    runner.run(root, output, "cpu")
    import json
    report = json.loads((output / "value-standard-summary.json").read_text())
    assert report["selected_step"] == 0 and report["baseline_preserved"]
    assert report["development_measured"] is True and report["confirmation_measured"] is False
    assert report["latest_confirmation"] is None
    assert measured == ["baseline-train-probe.jsonl", "stage-1-train_probe.jsonl",
                        "baseline-development-real.jsonl", "baseline-development-replay.jsonl",
                        "step-1-development-real.jsonl", "step-1-development-replay.jsonl"]
    assert (output / "best.pt").read_bytes() == (root / "checkpoint/standard.pt").read_bytes()
    assert (output / "baseline-teacher-forced.json").is_file()
    assert (output / "stage-1-train_probe-teacher-forced.json").is_file()
    assert (output / "ai05-comparison.json").is_file()
    assert (output / "optimizer-diagnostics.jsonl").is_file()
    assert output.with_suffix(".zip").is_file()


def test_curriculum_phase_boundaries_and_train_gate_do_not_promote_copy_accuracy():
    budget = {"curriculum_stage_steps": 64, "warmup_steps": 192}
    assert [training_phase(s, budget)[0] for s in (1, 64, 65, 128, 129, 192, 193)] == [
        "reading_copy", "reading_copy", "reading_direct", "reading_direct", "train_probe", "train_probe", "train"]
    assert training_phase(65, budget)[1] == 1
    assert stage_learned({"raw": {"answerable": {"cases": 32, "rate": 0.5},
                                  "refusal": {"cases": 0, "rate": None}}})
    assert not stage_learned({"raw": {"answerable": {"cases": 24, "rate": 0.5},
                                      "refusal": {"cases": 8, "rate": 0.5}}})


def test_curriculum_selects_existing_targets_with_unique_parents_and_no_eval():
    class Characters:
        def encode(self, text, add_special_tokens=False):
            return SimpleNamespace(ids=list(text))
        def token_to_id(self, token):
            return 1
    rows = []
    for i in range(64):
        name = f"Loài mẫu {i}"
        question = name + " phân bố ở đâu?"
        kind = "copy_sentence" if i < 32 else "direct"
        if kind == "copy_sentence":
            question = "Trích nguyên văn một câu trả lời từ nguồn cho yêu cầu: " + question
        rows.append({"example_id": str(i), "parent_example_id": str(i), "kind": kind,
            "partition": "train", "training_permitted": True, "expected_refusal": False,
            "section": "distribution", "question": question, "history": [],
            "approved_answer": "Ghi nhận tại Huế. [1]", "auxiliary_training_task": kind == "copy_sentence",
            "evidence": [{"number": 1, "document_id": str(i), "title": name + " - distribution",
                          "content": "Ghi nhận tại Huế.", "source_url": f"https://example.org/{i}"}]})
    original = deepcopy(rows)
    pools = reading_curriculum(rows, Characters(), 4096)
    assert len(pools["reading_copy"]) == 32 and len(pools["reading_direct"]) == 24
    assert all(r == rows[int(r["example_id"])] for pool in pools.values() for r in pool)
    assert rows == original
    with pytest.raises(ValueError, match="TRAIN"):
        reading_curriculum([{**rows[0], "partition": "validation"}], Characters(), 4096)
