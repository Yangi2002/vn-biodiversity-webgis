from types import SimpleNamespace

import torch

from stac_bot import evidence_reader
from stac_bot.train_evidence_reader import make_cases, score_cases


def test_reader_cites_the_selected_evidence_and_refuses_without_it(monkeypatch):
    positive = {'document_id': 'supported', 'content': 'Chỉ số NDVI ghi nhận 0,48 theo nguồn.'}
    distractor = {'document_id': 'other', 'content': 'Chỉ số NDVI ghi nhận 0,62 ở vùng khác.'}
    reader = evidence_reader.EvidenceReader(2)
    monkeypatch.setattr(reader, 'forward', lambda features: features[:, 0])
    monkeypatch.setattr(evidence_reader, 'reader_features', lambda generator, requests: [
        torch.tensor([[10.0 if doc['document_id'] == 'supported' else -10.0] for doc in docs])
        for _, _, docs in requests
    ])
    generator = SimpleNamespace()
    prediction = reader.answer(generator, 'Chỉ số NDVI là bao nhiêu?', [distractor, positive])
    refusal = reader.answer(generator, 'Chỉ số NDVI là bao nhiêu?', [distractor])
    assert prediction['answer'] == positive['content'] + ' [1]'
    assert prediction['sources'][0]['document_id'] == 'supported'
    assert refusal['answer'] == evidence_reader.REFUSAL
    assert refusal['sources'] == []


def test_heldout_scorer_rejects_an_extra_cited_source_and_false_refusal():
    records = [
        {'entity_id': 'species1', 'required_sources': ['a'], 'quality_axis': 'profile', 'evidence': [
            {'document_id': 'a', 'group': 'species', 'content': 'Loài một có tên khoa học là Species prima.'}]},
        {'entity_id': 'species2', 'required_sources': ['b'], 'quality_axis': 'profile', 'evidence': [
            {'document_id': 'b', 'group': 'species', 'content': 'Loài hai có tên khoa học là Species secunda.'}]},
    ]
    positive, removed = make_cases(records, seed=29)[:2]
    assert [doc['document_id'] for doc in removed['options']] == ['b']
    correct = evidence_reader.render_selection(records[0]['evidence'])
    extra = evidence_reader.render_selection(positive['options'])
    refused = evidence_reader.render_selection([])
    assert score_cases([positive, removed], [correct, refused])['scores']['source_removed']['passed'] == 1
    assert score_cases([positive], [extra])['scores']['grounded']['passed'] == 0
    assert score_cases([positive], [refused])['false_refusals'] == 1
