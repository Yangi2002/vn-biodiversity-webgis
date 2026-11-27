from types import SimpleNamespace

from biodiversity_ai.llm.instruction_data import encode_example, render_prompt, screening_reasons


class CharacterTokenizer:
    def token_to_id(self, token):
        return 2 if token == "<eos>" else None

    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(ids=[ord(c) + 10 for c in text])


def example():
    return {"question": "Describe A", "entity_ids": ["A"], "approved": True,
            "approved_answer": "A has wings. [1]", "should_abstain": False,
            "evidence": [{"number": 1, "title": "A", "entity_id": "A",
                          "content": "A has wings.", "source_name": "fixture"}]}


def test_labels_shift_once_and_supervise_answer_and_eos_only():
    row, tok = example(), CharacterTokenizer()
    prefix = tok.encode(render_prompt(row)).ids
    answer = tok.encode(" " + row["approved_answer"]).ids + [2]
    encoded = encode_example(row, tok, 4096)
    assert encoded["input_ids"] == (prefix + answer)[:-1]
    assert encoded["labels"] == ([-100] * len(prefix) + answer)[1:]
    assert encoded["labels"][-1] == 2
    assert sum(label != -100 for label in encoded["labels"]) == len(answer)


def test_long_example_is_not_silently_truncated():
    assert encode_example(example(), CharacterTokenizer(), 8) is None


def test_invalid_citations_are_quarantined():
    row = example()
    row["approved_answer"] = "Claim [2]"
    assert "invalid_citation" in screening_reasons(row)


def test_known_wrong_entity_is_not_positive_training_data():
    row = example()
    row["evidence"][0]["entity_id"] = "B"
    assert "wrong_entity_evidence" in screening_reasons(row)


def test_noise_is_flagged_not_rewritten_as_truth():
    row = example()
    row["evidence"][0]["content"] += " footer"
    assert "noise_requires_review" in screening_reasons(row)


def test_history_is_in_prompt_but_target_answer_is_not():
    row = example()
    row["history"] = [{"role": "user", "content": "Tell me about A"},
                      {"role": "assistant", "content": "Previous answer"}]
    row["question"] = "Where does it live?"
    row["approved_answer"] = "SECRET_TARGET [1]"
    prompt = render_prompt(row)
    assert "Previous answer" in prompt
    assert "Where does it live?" in prompt
    assert "SECRET_TARGET" not in prompt
