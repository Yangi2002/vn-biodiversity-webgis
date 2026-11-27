import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from biodiversity_ai.llm.evidence_policy import informative_answer, lexical_support, output_diagnostics
from biodiversity_ai.llm.evidence_reading import (
    guard_challenges, reading_cases, score_reading_answer, summarize_reading,
)
from biodiversity_ai.llm.training_data import file_hash


@pytest.mark.parametrize("text", ["", "[1]", "Loài này. [1]", "Tình trạng: Loài này. [1]",
                                  "Có đặc điểm. [1]", "Nó là loài này. [1]"])
def test_vacuous_answer_is_blocked_even_if_its_words_are_in_source(text):
    evidence = [{"number": 1, "title": "Rắn cát - conservation",
                 "content": "Loài này bị săn bắt. Tình trạng: Loài này. Có đặc điểm. Nó là loài này."}]
    result = output_diagnostics(text, evidence, "Tình trạng và biện pháp bảo tồn Rắn cát là gì?")
    assert result["guard_reason"] == "uninformative_answer"
    assert result["guard_is_model_output"] is False
    assert not result["informative_answer"]


@pytest.mark.parametrize("answer", ["VU [1]", "Có độc. [1]", "70 mm. [1]", "Việt Nam. [1]"])
def test_short_answers_can_still_contain_information(answer):
    assert informative_answer(answer)


def test_negation_and_numeric_boundaries_are_not_silently_dropped():
    assert not lexical_support("Có độc. [1]", [{"number": 1, "content": "Loài này không có độc."}])
    assert lexical_support("Không có độc. [1]", [{"number": 1, "content": "Loài này không có độc."}])
    assert not lexical_support("70 mm. [1]", [{"number": 1, "content": "Vỏ dài 170 mm."}])
    assert lexical_support("170 mm. [1]", [{"number": 1, "content": "Vỏ dài 170 mm."}])


@pytest.mark.parametrize("control", guard_challenges(), ids=lambda c: c["case"]["example_id"] + ":" + str(c["allow"]))
def test_guard_controls_include_supported_answers_and_failures(control):
    case = control["case"]
    diagnostic = output_diagnostics(control["answer"], case["evidence"], case["question"], case["history"])
    assert (diagnostic["guard_reason"] is None) == control["allow"]


def test_all_reference_answers_pass_synthetic_task_checks():
    cases = reading_cases()
    assert len({r["example_id"] for r in cases}) == len(cases)
    for row in cases:
        assert row["synthetic"] and row["training_permitted"] is False
        assert score_reading_answer(row, row["expected_answer"])["task_pass"], row["example_id"]


def test_refusing_everything_cannot_pass_the_reading_suite():
    from biodiversity_ai.llm.instruction_data import REFUSAL
    rows = [{**r, "score": score_reading_answer(r, REFUSAL)} for r in reading_cases()]
    summary = summarize_reading(rows)
    assert summary["task_pass"] == sum(r["expected_refusal"] for r in rows)
    assert not any(summary["pair_results"].values())


def test_answer_must_change_when_evidence_changes():
    cases = {r["example_id"]: r for r in reading_cases()}
    assert score_reading_answer(cases["size-70"], "Vỏ dài 70 mm. [1]")["task_pass"]
    assert not score_reading_answer(cases["size-170"], "Vỏ dài 70 mm. [1]")["task_pass"]
    assert not score_reading_answer(cases["size-70"], "Loài này. [1]")["task_pass"]
    assert not score_reading_answer(cases["citation-two"], "Vỏ dài 70 mm. [1]")["task_pass"]


def test_rescoring_preserves_raw_predictions_and_marks_only_new_guard(tmp_path):
    script = Path(__file__).parents[1] / "scripts/review_guard_reading.py"
    spec = importlib.util.spec_from_file_location("guard_reading_review_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    row = {"example_id": "r1", "question": "Tình trạng và biện pháp bảo tồn Rắn cát là gì?",
           "answer": "Loài này. [1]", "guard_reason": None, "guarded_answer": "Loài này. [1]",
           "review": {"grounded": None}, "evidence": [{"number": 1, "title": "Rắn cát - conservation",
                                                       "content": "Loài này bị săn bắt."}]}
    name = "evaluation-provided-controlled/candidate-predictions.jsonl"
    source = tmp_path / "prediction.jsonl"
    source.write_text(json.dumps(row) + "\n", encoding="utf-8")
    archive_path = tmp_path / "original.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr(name, source.read_bytes())
        archive.writestr("checksums.json", json.dumps({name: file_hash(source)}))
    output = tmp_path / "review"
    output.mkdir()
    before = file_hash(archive_path)
    with ZipFile(archive_path) as archive:
        report = module.rescore_archive(archive, output)
    result = json.loads((output / "rescored" / name).read_text(encoding="utf-8"))
    assert all(result[k] == v for k, v in row.items())
    assert result["posthoc_guard_v3"]["guard_reason"] == "uninformative_answer"
    assert report[name]["new_guard_allowed"] == 0
    assert file_hash(archive_path) == before
