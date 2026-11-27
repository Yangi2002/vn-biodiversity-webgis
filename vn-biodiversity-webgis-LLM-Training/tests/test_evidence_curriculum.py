from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest

from biodiversity_ai.llm.evidence_curriculum_data import (
    FAMILIES, fact, make_partition, score_answer, summarize, validate_partitions,
)
from biodiversity_ai.llm.evidence_curriculum import development_probe, rank_candidate, training_pool
from biodiversity_ai.llm.evidence_reading import reading_cases
from biodiversity_ai.llm.instruction_data import REFUSAL, render_prompt
from biodiversity_ai.llm.small_learning_data import PROTECTED_DEVELOPMENT_SHA256
from biodiversity_ai.llm.training_data import records_hash


def partitions():
    return {name: make_partition(name, 2) for name in ("train", "validation", "assessment")}


def test_generator_is_deterministic_and_partitions_are_disjoint():
    data = partitions()
    audit = validate_partitions(data)
    assert data["train"] == make_partition("train", 2)
    assert all(len(rows) == 48 for rows in data.values())
    assert audit["protected_regression_sha256"] == PROTECTED_DEVELOPMENT_SHA256
    assert records_hash(reading_cases()) == PROTECTED_DEVELOPMENT_SHA256
    assert audit["images_included"] is False
    assert {r["kind"] for r in data["train"]} == set(FAMILIES)


def test_authored_targets_pass_without_using_guard_replacements():
    for rows in partitions().values():
        for row in rows:
            assert score_answer(row, row["expected_answer"])["task_pass"], row["example_id"]
            assert row["synthetic"] is True
            assert row["human_scientific_review"] is False
            assert all(e["source_url"].startswith("urn:stac-bot:synthetic:") for e in row["evidence"])


def test_counterfactual_pairs_require_answer_changes_and_variable_citations():
    rows = make_partition("train", 8)
    pairs = {}
    for row in rows:
        if row["pair_id"]:
            pairs.setdefault(row["pair_id"], []).append(row)
    for pair in pairs.values():
        assert len(pair) == 2
        assert pair[0]["question"] == pair[1]["question"]
        assert pair[0]["expected_answer"] != pair[1]["expected_answer"]
        assert not score_answer(pair[1], pair[0]["expected_answer"])["task_pass"]
    citations = {r["required_citations"][0] for r in rows if r["kind"] == "distractor"}
    assert len(citations) > 1
    positive, _ = fact("train", 0, "description", 0)
    negative, _ = fact("train", 0, "description", 1)
    assert negative.startswith("Không ")
    assert positive.lower() in negative.lower()


def test_refusal_plus_an_invented_claim_is_not_a_correct_refusal():
    row = next(r for r in make_partition("train", 2) if r["kind"] == "no_evidence")
    assert score_answer(row, REFUSAL)["task_pass"]
    assert not score_answer(row, REFUSAL + " Loài này có độc.")["task_pass"]


def test_later_entity_switch_and_source_update_are_present():
    rows = make_partition("train", 2)
    followup = next(r for r in rows if r["kind"] == "history_switch")
    assert len(followup["history"]) == 4
    assert followup["question"] in ("Nó phân bố ở đâu?", "Đặc điểm nhận dạng của nó là gì?")
    assert followup["entity_ids"][0] == followup["evidence"][0]["entity_id"]
    update = next(r for r in rows if r["kind"] == "updated_evidence")
    assert update["history"][-1]["content"] != update["expected_answer"]
    assert score_answer(update, update["expected_answer"])["task_pass"]
    assert not score_answer(update, update["history"][-1]["content"])["task_pass"]


def test_heldout_records_cannot_be_marked_as_train_or_copied_across_partitions():
    data = partitions()
    data["validation"][0]["training_permitted"] = True
    with pytest.raises(ValueError, match="permissions"):
        validate_partitions(data)
    data = partitions()
    copied = deepcopy(data["train"][0])
    copied["partition"] = "assessment"
    copied["training_permitted"] = False
    data["assessment"][0] = copied
    with pytest.raises(ValueError, match="overlap"):
        validate_partitions(data)


def test_training_phases_never_use_assessment_or_development():
    train = make_partition("train", 2)
    phase, pool = training_pool(train, 100, 1200)
    assert phase == "short_reading"
    assert {r["kind"] for r in pool} <= {"direct", "no_evidence"}
    phase, pool = training_pool(train, 400, 1200)
    assert phase == "source_and_citation"
    assert not any(r["history"] for r in pool)
    phase, pool = training_pool(train, 1200, 1200)
    assert phase == "conversation_and_updates"
    assert {r["kind"] for r in pool} == set(FAMILIES)
    with pytest.raises(ValueError, match="Only permitted"):
        training_pool(make_partition("assessment", 2), 1200, 1200)


def test_selection_probe_contains_full_pairs_and_every_family():
    rows = make_partition("validation", 4)
    probe = development_probe(rows)
    assert len(probe) == 48
    assert {r["kind"] for r in probe} == set(FAMILIES)
    assert all(r["partition"] == "validation" for r in probe)
    assert len({render_prompt(r) for r in probe}) == len(probe)


def test_checkpoint_rank_prefers_correct_answers_over_lower_loss():
    row = make_partition("validation", 2)[0]
    correct = [{**row, "score": {"task_pass": True}}]
    wrong = [{**row, "score": {"task_pass": False}}]
    assert rank_candidate(correct, 4.0) > rank_candidate(wrong, 0.01)
    with pytest.raises(ValueError, match="Non-finite"):
        rank_candidate(correct, float("nan"))


def test_new_kaggle_cell_keeps_environment_local_and_returns_no_namespace():
    script = Path(__file__).parents[1] / "scripts/prepare_evidence_curriculum.py"
    spec = importlib.util.spec_from_file_location("evidence_curriculum_builder_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import ast
    tree = ast.parse(module.KAGGLE_CELL)
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    assert any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "environment" for t in n.targets)
               for n in main.body)
    assert not any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "environment" for t in n.targets)
                   for n in tree.body)
    assert "evidence-curriculum-manifest.json" in module.KAGGLE_CELL
    assert "--research-directory" not in module.KAGGLE_CELL
    assert "biodiversity_ai.llm.evidence_curriculum" in module.KAGGLE_CELL
