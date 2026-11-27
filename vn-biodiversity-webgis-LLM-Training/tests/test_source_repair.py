from copy import deepcopy

import pytest

from biodiversity_ai.llm.grounded_sources import checked_url, snapshot_hash, source_registry, source_response
from biodiversity_ai.llm.instruction_data import REFUSAL
from biodiversity_ai.llm.source_repair_data import (
    VERSION, make_examples, metrics, prepare_records, reviewed_feedback, score_prediction,
    split_validation, validate_separation, validation_coverage,
)
from biodiversity_ai.llm.source_repair_training import eligible_checkpoint, epoch_order


def reviews(part="train"):
    rows = []
    for index in range(3):
        name = f"Loài kiểm thử {part} {index}"
        for section, claim, question, intent in (
                ("identification", f"Vỏ dài {70 + index} mm.", f"{name} có đặc điểm nhận dạng như thế nào?", "species_identification"),
                ("distribution", f"Ghi nhận tại Địa điểm {index}.", f"{name} phân bố ở đâu?", "species_distribution")):
            identity = f"{part}:{index}:{section}"
            rows.append({"example_id": identity, "partition": part, "question": question, "intent": intent,
                "entity_ids": [f"species:{part}:{index}"], "approved": True, "approved_answer": claim + " [1]",
                "should_abstain": False, "evidence": [{"number": 1, "document_id": identity,
                    "entity_id": f"species:{part}:{index}", "title": f"{name} - {section}",
                    "content": f"{name}\n{claim}", "source_name": "test_snapshot",
                    "source_url": f"https://example.org/{part}/{index}/{section}"}]})
    return rows


def original_refusals(count=20):
    base = reviews("validation")[0]
    result = []
    for index in range(count):
        row = deepcopy(base)
        row.update({"example_id": f"original-refusal-{index}", "question": f"Câu hỏi thiếu bằng chứng {index}?",
                    "should_abstain": True, "approved_answer": (REFUSAL if index % 2 == 0 else
                        "Không đủ dữ liệu trong bằng chứng được cung cấp để trả lời."),
                    "history": [{"role": "user", "content": "Giữ nguyên history gốc."}]})
        if index % 2 == 0:
            row["evidence"] = []
        result.append(row)
    return result


def test_all_twenty_original_refusals_are_kept_verbatim_once_in_validation():
    raw = [*reviews("validation"), *original_refusals()]
    accepted, queue = prepare_records(raw, "validation")
    assert not queue
    examples = make_examples(accepted, "validation")
    retained = {r["example_id"]: r for r in examples if r["kind"] == "original_refusal"}
    assert len(retained) == 20
    for original in raw[-20:]:
        row = retained[original["example_id"]]
        for key, value in original.items():
            assert row[key] == value
        assert row["expected_refusal"] and not row["training_permitted"]
        assert score_prediction(row, row["approved_answer"])["task_pass"]
        assert not score_prediction(row, row["approved_answer"])["source_extract_verified"]
    coverage = validation_coverage(raw, examples, queue)
    assert coverage["complete"] and coverage["original_rows"] == 26
    assert coverage["represented_parent_rows"] == 26
    assert coverage["retained_original_refusal_rows"] == 20


def test_coverage_detects_lost_changed_and_duplicated_original_refusals():
    raw = [*reviews("validation"), *original_refusals()]
    examples = make_examples(raw, "validation")
    dropped = [r for r in examples if r["kind"] != "original_refusal"]
    coverage = validation_coverage(raw, dropped)
    assert not coverage["complete"]
    assert len(coverage["missing_parent_ids"]) == 20
    assert len(coverage["unaccounted_original_refusal_ids"]) == 20
    changed = deepcopy(examples)
    next(r for r in changed if r["kind"] == "original_refusal")["question"] = "Question was changed"
    with pytest.raises(ValueError, match="Original refusal changed"):
        validation_coverage(raw, changed)
    duplicated = [*examples, next(r for r in examples if r["kind"] == "original_refusal")]
    with pytest.raises(ValueError, match="duplicate original refusal"):
        validation_coverage(raw, duplicated)


def test_quarantined_original_refusal_blocks_acceptance_without_silent_omission():
    raw = [*reviews("validation"), *original_refusals()]
    raw[-1]["approved"] = False
    accepted, queue = prepare_records(raw, "validation")
    coverage = validation_coverage(raw, make_examples(accepted, "validation"), queue)
    assert coverage["quarantined_parent_rows"] == 1
    assert not coverage["complete"] and not coverage["missing_parent_ids"]
    assert coverage["missing_original_refusal_ids"] == [raw[-1]["example_id"]]
    assert not coverage["unaccounted_original_refusal_ids"]


def test_original_wrong_source_refusal_stays_with_the_source_owner_in_same_subset():
    raw = []
    for index in range(24):
        row = deepcopy(reviews("validation")[0])
        entity = f"species:split-fixture:{index}"
        row.update(example_id=f"split-row-{index}", entity_ids=[entity])
        row["evidence"][0].update(document_id=f"split-doc-{index}", entity_id=entity)
        raw.append(row)
    negative = deepcopy(raw[0])
    negative.update(example_id="original-wrong-source", should_abstain=True, approved_answer=REFUSAL)
    # This source isn't raw[1]'s reviewed primary document, but belongs to that entity.
    negative["evidence"] = [{**deepcopy(raw[1]["evidence"][0]), "document_id": "extra-source-of-entity-1"}]
    raw.append(negative)
    documents = [negative["evidence"][0]]
    subsets = split_validation(raw, documents)
    owner = {r["example_id"]: part for part, rows in subsets.items() for r in rows}
    assert owner["split-row-0"] == owner["split-row-1"] == owner["original-wrong-source"]
    reversed_subsets = split_validation(list(reversed(raw)), documents)
    assert owner == {r["example_id"]: part for part, rows in reversed_subsets.items() for r in rows}
    assert sum(len(rows) for rows in subsets.values()) == len(raw)


@pytest.mark.parametrize("answer", [REFUSAL, "Không đủ dữ liệu trong bằng chứng được cung cấp để trả lời."])
def test_refusal_is_never_counted_as_a_verified_source_extract(answer):
    row = make_examples(reviews("validation"), "validation")[0]
    score = score_prediction(row, answer)
    assert score["model_refused"]
    assert not score["task_pass"] and not score["source_extract_verified"]
    negative = next(r for r in make_examples(reviews("validation"), "validation") if r["expected_refusal"])
    score = score_prediction(negative, answer)
    assert score["task_pass"] and score["model_refused"]
    assert not score["source_extract_verified"]
    assert not score_prediction(negative, answer + " Vỏ dài 999 mm. [1]")["task_pass"]
    supported = score_prediction(row, row["expected_answer"])
    assert supported["task_pass"] and supported["source_extract_verified"]
    assert not supported["model_refused"]


def test_original_refusals_have_the_95_percent_threshold_not_80_percent():
    examples = make_examples([*reviews("validation"), *original_refusals()], "validation")
    predictions = [{**r, "score": score_prediction(r, r["expected_answer"])} for r in examples]
    retained = [r for r in predictions if r["kind"] == "original_refusal"]
    retained[0]["score"] = score_prediction(retained[0], "Bịa một đáp án. [1]")
    assert metrics(predictions)["proxy_thresholds_met"]
    retained[1]["score"] = score_prediction(retained[1], "Bịa một đáp án. [1]")
    report = metrics(predictions)
    assert report["original_refusal"] == {"cases": 20, "passed": 18}
    assert not report["proxy_thresholds_met"]


def checkpoint_report(answerable, conversation, refusal):
    return {name: {"cases": cases, "passed": passed, "rate": passed / cases}
            for name, cases, passed in (("answerable", 100, answerable),
                ("conversation", 40, conversation), ("refusal", 40, refusal))}


def test_checkpoint_selection_rejects_refusal_only_gain_and_requires_reading_success():
    baseline = checkpoint_report(0, 0, 10)
    assert not eligible_checkpoint(checkpoint_report(0, 0, 40), baseline, baseline)
    assert not eligible_checkpoint(checkpoint_report(10, 0, 40), baseline, baseline)
    assert not eligible_checkpoint(checkpoint_report(10, 3, 9), baseline, baseline)
    selected = checkpoint_report(10, 3, 12)
    assert eligible_checkpoint(selected, baseline, baseline)
    assert not eligible_checkpoint(checkpoint_report(11, 2, 15), baseline, selected)
    assert not eligible_checkpoint(checkpoint_report(9, 4, 20), baseline, selected)
    assert not eligible_checkpoint(checkpoint_report(11, 4, 11), baseline, selected)
    assert eligible_checkpoint(checkpoint_report(11, 4, 12), baseline, selected)
    incomplete = checkpoint_report(12, 4, 12)
    incomplete["conversation"]["cases"] = 0
    assert not eligible_checkpoint(incomplete, baseline, selected)
    incomplete["conversation"]["cases"] = 39
    assert not eligible_checkpoint(incomplete, baseline, selected)


def test_old_bundle_without_refusal_coverage_must_be_rebuilt(tmp_path):
    import json
    from biodiversity_ai.llm.source_repair_training import verify_bundle
    (tmp_path / "source-repair-manifest.json").write_text(json.dumps({
        "run_type": "real_source_repair_v1", "source": {"archive_member": "latest.pt"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="Rebuild the bundle"):
        verify_bundle(tmp_path)


def test_author_targets_survive_citation_shuffling_and_conversation_changes():
    rows = make_examples(reviews(), "train")
    assert all(score_prediction(row, row["expected_answer"])["task_pass"] for row in rows)
    assert {r["kind"] for r in rows} == {"direct", "distractor", "followup", "history_switch",
        "explicit_switch", "no_evidence", "wrong_entity", "wrong_section", "ambiguous",
        "intent_switch", "multi_turn", "updated_evidence", "copy_sentence"}
    distractors = [r for r in rows if r["kind"] == "distractor"]
    assert any("[2]" in r["expected_answer"] for r in distractors)
    for row in distractors:
        response = source_response(row["expected_answer"], row["evidence"])
        assert response["accepted"]
        assert response["sources"][0]["document_id"] == row["parent_example_id"]
    assert len({r["example_id"] for r in rows}) == len(rows)


def test_feedback_with_citation_two_uses_the_cited_entity_and_facet():
    raw = reviews()
    feedback = next(r for r in make_examples(raw, "train")
                    if r["kind"] == "distractor" and r["section"] == "distribution" and "[2]" in r["approved_answer"])
    regenerated = make_examples([feedback, *raw], "train")
    followup = next(r for r in regenerated if r["parent_example_id"] == feedback["example_id"] and r["kind"] == "followup")
    assert followup["section"] == "distribution"
    assert followup["question"] == "Nó phân bố ở đâu?"
    assert score_prediction(followup, followup["expected_answer"])["task_pass"]


def test_wrong_section_can_use_a_same_entity_corpus_snapshot_without_extra_target_facts():
    raw = [r for r in reviews() if r["intent"] == "species_distribution"]
    documents = [{**r["evidence"][0], "entity_id": r["entity_ids"][0]} for r in reviews()
                 if r["intent"] == "species_identification"]
    generated = make_examples(raw, "train", documents)
    negatives = [r for r in generated if r["kind"] == "wrong_section"]
    assert len(negatives) == len(raw)
    assert all(r["approved_answer"] == REFUSAL for r in negatives)
    assert all(r["evidence"][0]["entity_id"] == r["entity_ids"][0] for r in negatives)


def test_wrong_fact_with_valid_citation_and_generated_link_are_rejected():
    row = reviews()[0]
    assert not source_response("Vỏ dài 170 mm. [1]", row["evidence"])["accepted"]
    assert not source_response("Vỏ dài 70 mm. [9]", row["evidence"])["accepted"]
    assert not source_response("Vỏ dài 70 mm. [1] https://invented.example/paper", row["evidence"])["accepted"]
    assert source_response("Vỏ dài 70 mm. [1]", row["evidence"])["sources"][0]["url"] == row["evidence"][0]["source_url"]
    assert not source_response("Vỏ dài 70 mm. [1]", [])["accepted"]
    assert source_response(REFUSAL, [])["accepted"]


def test_negation_may_not_be_dropped_from_the_snapshot():
    row = reviews()[0]
    row["evidence"][0]["content"] = "Loài kiểm thử\nKhông có độc."
    assert not source_response("Có độc. [1]", row["evidence"])["accepted"]
    assert source_response("Không có độc. [1]", row["evidence"])["accepted"]


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///tmp/source", "https://user:secret@example.org/x",
                                  "https://example.org/a b", "https://example.org/\nsecret", "not-a-url"])
def test_invalid_source_urls_are_never_presented(url):
    with pytest.raises(ValueError):
        checked_url(url)


def test_paper_metadata_is_preserved_without_claiming_external_verification():
    evidence = reviews()[0]["evidence"]
    evidence[0]["metadata"] = {"source_type": "paper", "doi": "10.1234/fixture", "authors": ["A"],
                               "publication_title": "Fixture paper", "year": 2026}
    source = source_registry(evidence)["1"]
    assert source["doi"] == "10.1234/fixture"
    assert source["publication_title"] == "Fixture paper"
    assert source["external_url_verified"] is False
    duplicated = [evidence[0], deepcopy(evidence[0])]
    with pytest.raises(ValueError, match="Duplicate"):
        source_registry(duplicated)


def test_unverified_train_and_validation_references_are_explicitly_queued():
    train = reviews()
    train[0]["approved_answer"] = "Vỏ dài 999 mm. [1]"
    accepted, queue = prepare_records(train, "train")
    assert len(accepted) == 5 and len(queue) == 1
    validation = reviews("validation")
    validation[0]["approved_answer"] = "Vỏ dài 999 mm. [1]"
    accepted, queue = prepare_records(validation, "validation")
    assert len(accepted) == 5 and len(queue) == 1
    assert queue[0]["reasons"] == ["reference_requires_manual_source_review"]
    validate_separation(train, validation)
    validation[0]["entity_ids"] = train[0]["entity_ids"]
    with pytest.raises(ValueError, match="entity overlap"):
        validate_separation(train, validation)


def test_feedback_needs_review_exact_snapshot_and_training_entities_only():
    row = reviews()[0]
    row["review"] = {"approved_for_training": True, "reviewer": "Owner"}
    row["evidence"][0]["reviewed_content_sha256"] = snapshot_hash(row["evidence"][0]["content"])
    allowed = set(row["entity_ids"])
    assert reviewed_feedback([row], allowed, set())[0]["feedback_imported"]
    with pytest.raises(ValueError, match="held-out"):
        reviewed_feedback([row], allowed, allowed)
    row["evidence"][0]["content"] += " changed"
    with pytest.raises(ValueError, match="snapshot"):
        reviewed_feedback([row], allowed, set())
    row["review"]["approved_for_training"] = False
    with pytest.raises(ValueError, match="approval"):
        reviewed_feedback([row], allowed, set())


def test_proxy_gate_does_not_count_guard_replacements_or_hide_a_bad_facet():
    rows = make_examples(reviews("validation"), "validation")
    predictions = [{**r, "score": score_prediction(r, r["expected_answer"])} for r in rows]
    perfect = metrics(predictions)
    assert perfect["proxy_thresholds_met"] is True
    assert perfect["release_ready"] is False
    assert perfect["scientific_factuality_review_complete"] is False
    for row in predictions:
        if not row["expected_refusal"] and row["section"] == "identification":
            row["score"] = score_prediction(row, "Câu không có trong nguồn. [1]")
            row["presentation"] = {"answer": row["expected_answer"]}
    successful = [r for r in predictions if not r["expected_refusal"] and r["score"]["task_pass"]]
    expanded = predictions + [deepcopy(r) for r in successful for _ in range(20)]
    result = metrics(expanded)
    assert result["answerable"]["rate"] > 0.8
    assert result["proxy_thresholds_met"] is False
    assert result["by_section"]["identification"]["rate"] == 0


def test_epoch_sampler_visits_every_positive_and_is_deterministic():
    rows = make_examples(reviews(), "train")
    order = epoch_order(rows, 3407)
    assert order == epoch_order(rows, 3407)
    assert {i for i in order if not rows[i]["expected_refusal"]} == {
        i for i, r in enumerate(rows) if not r["expected_refusal"]}


def test_cached_transformer_matches_full_forward_and_keeps_checkpoint_keys():
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
    torch.manual_seed(3)
    model = StacTransformer(TransformerSettings(256, 2, 32, 4, 64, 64, 0.2)).eval()
    state = deepcopy(model.state_dict())
    assert "causal_mask" not in state
    x = torch.tensor([[4, 5, 6], [7, 8, 9]])
    with torch.inference_mode():
        ordinary, _ = model(x)
        cached, cache = model.forward_cached(x)
        torch.testing.assert_close(cached, ordinary, rtol=1e-4, atol=1e-5)
        for value in (10, 11, 12):
            new = torch.full((2, 1), value)
            x = torch.cat((x, new), dim=1)
            ordinary, _ = model(x)
            cached, cache = model.forward_cached(new, cache)
            torch.testing.assert_close(cached, ordinary[:, -1:], rtol=1e-4, atol=1e-5)
    assert set(model.state_dict()) == set(state)
    for key in state:
        torch.testing.assert_close(model.state_dict()[key], state[key], rtol=0, atol=0)
    model.load_state_dict(state, strict=True)
    model.train()
    with pytest.raises(ValueError, match="eval mode"):
        model.forward_cached(torch.tensor([[4]]))


def test_cached_greedy_generation_matches_uncached_model():
    torch = pytest.importorskip("torch")
    from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
    from biodiversity_ai.llm.source_repair_training import generate_raw
    class Tokenizer:
        def encode(self, text, add_special_tokens=False):
            return type("Encoding", (), {"ids": [5, 6, 7]})()
        def token_to_id(self, name):
            return 2
        def decode(self, ids, skip_special_tokens=True):
            return ",".join(map(str, ids))
    torch.manual_seed(7)
    model = StacTransformer(TransformerSettings(256, 2, 32, 4, 64, 32, 0.1)).eval()
    row = {"question": "test", "evidence": []}
    cached = generate_raw(model, Tokenizer(), row, 8, True)
    ordinary = generate_raw(model, Tokenizer(), row, 8, False)
    assert cached == ordinary


def test_cpu_diagnostic_performs_no_optimizer_steps_and_measures_actual_checkpoint(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    tokenizers = pytest.importorskip("tokenizers")
    import json
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import WhitespaceSplit
    from biodiversity_ai.llm.instruction_data import PROMPT_VERSION
    from biodiversity_ai.llm.source_diagnostic import run
    from biodiversity_ai.llm.source_protocol import evaluation_freeze, scoring_fingerprint
    from biodiversity_ai.llm.source_repair_data import donor_audit
    from biodiversity_ai.llm.ai05_evaluation import write_json
    from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
    from biodiversity_ai.llm.training_data import file_hash, records_hash

    root = tmp_path / "bundle"
    (root / "checkpoint").mkdir(parents=True)
    (root / "data").mkdir()
    vocabulary = {"<pad>": 0, "<unk>": 1, "<eos>": 2}
    vocabulary.update({f"token{i}": i for i in range(3, 256)})
    tokenizer = tokenizers.Tokenizer(WordLevel(vocabulary, unk_token="<unk>"))
    tokenizer.pre_tokenizer = WhitespaceSplit()
    tokenizer.save(str(root / "tokenizer.json"))
    config = {"generator": {"initialization": "random_weights", "pretrained_checkpoint": None,
        "layers": 1, "hidden_size": 16, "attention_heads": 2, "intermediate_size": 32,
        "context_length": 256, "dropout": 0.0}}
    (root / "transformer.json").write_text(json.dumps(config), encoding="utf-8")
    model = StacTransformer(TransformerSettings.from_config(root / "transformer.json", 256))
    source_manifest = {"config_sha256": file_hash(root / "transformer.json"),
        "tokenizer_sha256": file_hash(root / "tokenizer.json"), "revision": "value_focus_v1",
        "prompt_version": PROMPT_VERSION}
    torch.save({"model": model.state_dict(), "manifest": source_manifest, "step": 600}, root / "checkpoint/source.pt")
    audit, original_validation, evaluated_validation, data = {}, [], [], {}
    for part in ("train", "development", "confirmation"):
        raw = reviews(part)
        for row in raw:
            row["partition"] = "train" if part == "train" else "validation"
        rows = make_examples(raw, "train" if part == "train" else "validation")[:9]
        data[part] = rows
        if part != "train":
            parent_ids = {r["parent_example_id"] for r in rows}
            original_validation.extend(deepcopy(r) for r in raw if r["example_id"] in parent_ids)
            evaluated_validation.extend(rows)
        (root / f"data/{part}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        audit[part] = {"records_sha256": records_hash(rows)}
    (root / "data/original-validation.jsonl").write_text("".join(json.dumps(r) + "\n" for r in original_validation), encoding="utf-8")
    (root / "data/review-queue.jsonl").write_text("", encoding="utf-8")
    coverage = validation_coverage(original_validation, evaluated_validation)
    audits = {part: donor_audit(rows) for part, rows in data.items()}
    freeze = evaluation_freeze(data, coverage, audits, records_hash(original_validation), records_hash([]))
    write_json(root / "evaluation-freeze.json", freeze)
    probe = data["train"]
    (root / "data/diagnostic-probe.jsonl").write_text("".join(json.dumps(r) + "\n" for r in probe), encoding="utf-8")
    (root / "data/reference-review-template.jsonl").write_text("", encoding="utf-8")
    manifest = {"run_type": "real_source_repair_v1", "repair_policy_version": VERSION,
        "mode": "diagnostic", "evaluation_ready": freeze["ready"], "training_data_ready": True,
        "evaluation_freeze_sha256": file_hash(root / "evaluation-freeze.json"),
        "scoring_code_sha256": scoring_fingerprint(), "donor_audit": audits,
        "diagnostic_probe_sha256": records_hash(probe), "diagnostic_probe_audit": {},
        "checkpoint_training_pool_sha256": records_hash(probe),
        "validation_coverage": coverage, "source": {"archive_member": "latest.pt",
        "sha256": file_hash(root / "checkpoint/source.pt")}, "seed": 3407, "validation_quarantine_rows": 0,
        "data_audit": audit, "budget": {"epochs": 1, "batch_size": 2, "accumulate": 2,
        "learning_rate": 0.00002, "max_new_tokens": 2}, "files_sha256": {
        p.relative_to(root).as_posix(): file_hash(p) for p in root.rglob("*") if p.is_file()}}
    (root / "source-repair-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    output = tmp_path / "result"
    original_checkpoint_hash = file_hash(root / "checkpoint/source.pt")
    def forbid_optimizer(*args, **kwargs):
        raise AssertionError("Diagnostic must never create an optimizer")
    monkeypatch.setattr(torch.optim, "AdamW", forbid_optimizer)
    run(root, output, "cpu", cached=False)
    summary = json.loads((output / "diagnostic-summary.json").read_text(encoding="utf-8"))
    assert summary["checkpoint_step"] == 600 and summary["optimizer_steps"] == 0
    assert summary["ai04_complete"] is False and summary["release_ready"] is False
    assert summary["checkpoint"]["sha256"] == original_checkpoint_hash
    assert summary["validation_coverage"] == coverage
    assert file_hash(root / "checkpoint/source.pt") == original_checkpoint_hash
    assert not (output / "latest.pt").exists() and not (output / "best.pt").exists()
    assert (output / "probe-raw-predictions.jsonl").is_file()
    assert "controlled_generation" in json.loads((output / "probe-raw-predictions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert output.with_suffix(".zip").is_file()
