import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from biodiversity_ai.llm.evidence_policy import (
    banned_ngram_tokens, lexical_support, output_diagnostics,
    question_section, resolve_from_names,
)
from biodiversity_ai.llm.instruction_data import prepare, read_jsonl
from biodiversity_ai.llm.repair_training import repair_commands


def test_resolution_ignores_old_assistant_answer_and_uses_latest_user_entity():
    catalog = [("Cá hổ", "fish"), ("Rắn khuyết", "snake")]
    history = [{"role": "user", "content": "Mô tả Cá hổ"},
               {"role": "assistant", "content": "Rắn khuyết"}]
    assert resolve_from_names("Nó phân bố ở đâu?", history, catalog) == ["fish"]
    assert resolve_from_names("Rắn khuyết phân bố ở đâu?", history, catalog) == ["snake"]
    assert resolve_from_names("Cá hổ và Rắn khuyết", [], catalog) == ["fish", "snake"]
    assert resolve_from_names("Cá hổ đen", [], catalog + [("Cá hổ đen", "blackfish")]) == ["blackfish"]
    assert resolve_from_names("Cá hổ có giá trị hoặc công dụng gì?", [], catalog + [("Công", "plant")]) == ["fish"]


def test_question_intent_is_parsed_without_gold_intent():
    assert question_section("Sinh học và sinh thái của Cá hổ có gì đáng chú ý?") == "biology_ecology"
    assert question_section("Tình trạng bảo tồn của nó thế nào?") == "conservation"
    assert question_section("Xin chào") is None


def test_ngram_blocker_considers_only_generated_tokens():
    assert banned_ngram_tokens([1, 2, 3, 4, 1, 2, 3], 4) == {4}
    assert banned_ngram_tokens([1, 2], 4) == set()
    assert banned_ngram_tokens([1, 2, 1], 1) == {1, 2}


def test_guard_preserves_raw_bad_answer_and_does_not_claim_model_success():
    evidence = [{"number": 1, "content": "Vỏ dài khoảng 70 mm."}]
    bad = "Thân rễ dài 40 mm. [1]"
    diagnostics = output_diagnostics(bad, evidence)
    assert diagnostics["guard_reason"] == "not_lexically_verified"
    assert diagnostics["guard_is_model_output"] is False
    assert not lexical_support(bad, evidence)
    assert lexical_support("Vỏ dài khoảng 70 mm. [1]", evidence)
    assert not lexical_support("Vỏ dài khoảng 70 mm. [2]", evidence)
    assert not lexical_support("Vỏ dài khoảng 70 mm. Có độc. [1]", evidence)
    assert output_diagnostics("Vỏ dài khoảng 70 mm. [1]", evidence)["guard_is_model_output"]


def test_quoting_wrong_species_is_not_accepted_by_the_guard():
    evidence = [{"number": 1, "title": "Cá mè - distribution", "content": "Cá mè sống ở Việt Nam."}]
    result = output_diagnostics("Cá mè sống ở Việt Nam. [1]", evidence, "Cá hổ phân bố ở đâu?")
    assert result["guard_reason"] == "entity_or_section_unresolved"
    assert result["guard_is_model_output"] is False


class TinyTokenizer:
    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(ids=list(range(len(text.split()))))

    def token_to_id(self, token):
        return 2 if token == "<eos>" else None


def doc(identity, name, section, content):
    return SimpleNamespace(document_id=identity, entity_id=name, section=section,
                           title=f"{name} - {section}", content=content,
                           source_name="fixture", source_url="https://example.org/source")


def run_retrieval(tmp_path, monkeypatch, rows, documents, **options):
    from biodiversity_ai.assistant.evaluation import transformer_retrieval as module
    monkeypatch.setattr(module, "load_dataset_slice", lambda *args: SimpleNamespace(documents=documents))
    monkeypatch.setattr(module, "Tokenizer", SimpleNamespace(from_file=lambda path: TinyTokenizer()))
    dataset = tmp_path / "dataset"
    (dataset / "validation").mkdir(parents=True)
    (dataset / "validation/documents.jsonl").write_text("{}", encoding="utf-8")
    input_path, tokenizer_path = tmp_path / "input.jsonl", tmp_path / "tokenizer.json"
    input_path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    tokenizer_path.write_text("{}", encoding="utf-8")
    module.retrieve(dataset, input_path, tokenizer_path, tmp_path / "out", **options)
    return list(read_jsonl(tmp_path / "out/retrieved-input.jsonl"))


def test_retrieval_uses_entity_and_section_not_gold_and_invalidates_labels(tmp_path, monkeypatch):
    row = {"example_id": "1", "partition": "validation", "question": "Cá hổ phân bố ở đâu?",
           "entity_ids": ["WRONG_GOLD"], "intent": "WRONG_INTENT", "approved_answer": "old [9]",
           "should_abstain": True, "evidence": [{"number": 9, "document_id": "wrong"}],
           "input_ids": [999], "labels": [999]}
    documents = [doc("right", "Cá hổ", "distribution", "Cá hổ sống ở Việt Nam."),
                 doc("wrong-facet", "Cá hổ", "value_and_use", "Cá hổ phân bố ở đâu?"),
                 doc("wrong-entity", "Cá mè", "distribution", "Cá hổ phân bố ở đâu?")]
    [result] = run_retrieval(tmp_path, monkeypatch, [row], documents)
    assert [e["document_id"] for e in result["evidence"]] == ["right"]
    assert result["approved_answer"] is None and result["should_abstain"] is None
    assert result["reference_answer"] == "old [9]" and result["reference_should_abstain"] is True
    assert result["evaluation_reference_status"] == "requires_review_after_retrieval"
    assert "input_ids" not in result and "labels" not in result
    assert result["retrieval"]["gold_used_for_selection"] is False


@pytest.mark.parametrize("question", ["Loài chưa biết phân bố ở đâu?", "Cá hổ và Cá mè phân bố ở đâu?"])
def test_unknown_or_ambiguous_query_never_returns_other_species(tmp_path, monkeypatch, question):
    rows = [{"example_id": "1", "partition": "validation", "question": question}]
    documents = [doc("a", "Cá hổ", "distribution", "Việt Nam"), doc("b", "Cá mè", "distribution", "Việt Nam")]
    [result] = run_retrieval(tmp_path, monkeypatch, rows, documents)
    assert not result["evidence"]


def test_long_correct_document_is_a_provenance_bound_snippet(tmp_path, monkeypatch):
    content = "Cá hổ sống ở Việt Nam. " * 200
    row = {"example_id": "1", "partition": "validation", "question": "Cá hổ phân bố ở đâu?"}
    [result] = run_retrieval(tmp_path, monkeypatch, [row], [doc("a", "Cá hổ", "distribution", content)],
                             context=90, answer_budget=20)
    evidence = result["evidence"][0]
    assert content.startswith(evidence["content"])
    assert evidence["truncated"]
    assert evidence["source_char_span"] == [0, len(evidence["content"])]
    assert len(evidence["source_content_sha256"]) == 64


def test_repair_retunes_preserved_pretraining_and_compares_raw_and_controlled(tmp_path):
    root, research, output = tmp_path / "bundle", tmp_path / "preserved", tmp_path / "new"
    (root / "configs").mkdir(parents=True)
    (root / "configs/transformer.json").write_text(json.dumps({"generator": {"context_length": 512}}))
    plan = repair_commands(root, research, output)
    assert "--grounded-only" in plan[0]
    assert plan[1][plan[1].index("--checkpoint") + 1] == str(research / "pretraining/best.pt")
    assert not any(command[3] == "biodiversity_ai.llm.pretrain" for command in plan)
    for evaluation in plan[-4:]:
        assert evaluation[evaluation.index("--baseline") + 1] == str(research / "sft/best.pt")
        assert evaluation[evaluation.index("--checkpoint") + 1] == str(output / "sft/best.pt")
        assert "--final-test" not in evaluation
    assert [p[p.index("--no-repeat-ngram-size") + 1] for p in plan[-4:]] == ["0", "4", "0", "4"]


def test_grounded_train_quarantines_bad_answer_without_rewriting_validation(tmp_path, monkeypatch):
    import tokenizers
    monkeypatch.setattr(tokenizers, "Tokenizer", SimpleNamespace(from_file=lambda path: TinyTokenizer()))
    def row(identity, name, answer):
        return {"example_id": identity, "entity_ids": [name], "approved": True,
                "question": f"Mô tả {name}", "approved_answer": answer,
                "evidence": [{"number": 1, "title": f"{name} - description",
                              "content": f"{name} có cánh.", "source_name": "fixture"}]}
    train = [row("a", "Loài Alpha", "Loài Alpha có cánh. [1]"),
             {**row("b", "Loài Alpha", "Thân rễ dài 40mm. [1]"), "question": "Đặc điểm Loài Alpha"}]
    validation = [row("c", "Loài Beta", "Loài Beta có cánh. [1]")]
    for name, data in [("train", train), ("validation", validation)]:
        (tmp_path / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in data), encoding="utf-8")
    (tmp_path / "tokenizer.json").write_text("{}")
    common = [tmp_path / "train.jsonl", tmp_path / "validation.jsonl", tmp_path / "tokenizer.json"]
    prepare(*common, tmp_path / "old")
    report = prepare(*common, tmp_path / "new", grounded_only=True)
    assert report["counts"]["train:excluded:answer_not_lexically_supported_requires_review"] == 1
    assert (tmp_path / "old/validation.jsonl").read_bytes() == (tmp_path / "new/validation.jsonl").read_bytes()
    assert all(r["example_id"] != "b" for r in read_jsonl(tmp_path / "new/train.jsonl"))
