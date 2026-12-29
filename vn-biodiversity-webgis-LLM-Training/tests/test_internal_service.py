import threading
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from stac_bot import service,respond,retrieval


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('STAC_INTERNAL_KEY','test-key-'+'x'*32)
    monkeypatch.setattr(service.app.state,'generator',SimpleNamespace(checkpoint_sha256='a'*64),raising=False)
    monkeypatch.setattr(service.app.state,'request_lock',threading.Lock(),raising=False)
    return TestClient(service.app)


def headers():return {'X-Stac-Key':'test-key-'+'x'*32}


def test_internal_health_requires_key_and_pins_loaded_checkpoint(client):
    assert client.get('/internal/health').status_code==401
    data=client.get('/internal/health',headers=headers()).json()
    assert data['status']=='ready' and data['native_checkpoint_sha256']=='a'*64


def test_internal_response_preserves_real_answer_origin(client,monkeypatch):
    monkeypatch.setattr(service,'ask',lambda p:{'status':'generated','answer':'Nguồn. [1]',
        'answer_origin':'evidence_policy','model_inference_executed':False,'citation_numbers_valid':True,
        'sources':[{'document_id':'doc:1','content':'Nguồn.','source_name':'DB'}]})
    r=client.post('/internal/answer',headers=headers(),json={'question':'Mô tả loài?'})
    assert r.status_code==200
    data=r.json()
    assert data['answer_origin']=='evidence_policy' and not data['model_inference_executed']
    assert data['sources'][0]['number']==1 and data['model_kind']=='native_transformer'


def test_ambiguous_candidates_are_human_readable(client,monkeypatch):
    monkeypatch.setattr(service,'ask',lambda p:{'status':'ambiguous_species','answer':'Chọn hồ sơ cần tìm.',
        'candidates':[{'table':'animal_db_vn','species_id':'1','common_name':'Báo gấm','scientific_name':'Neofelis nebulosa'}]})
    data=client.post('/internal/answer',headers=headers(),json={'question':'Báo gấm?'}).json()
    assert data['requires_entity_resolution'] and data['candidates'][0]['names']==['Báo gấm']
    assert data['candidates'][0]['entity_id']=='species:animal_db_vn:1'


def test_busy_inference_is_not_started_twice(client):
    service.app.state.request_lock.acquire()
    try:assert client.post('/internal/answer',headers=headers(),json={'question':'q'}).status_code==429
    finally:service.app.state.request_lock.release()


def test_raw_no_evidence_preserves_backend_contract(client,monkeypatch):
    from stac_bot import evidence
    monkeypatch.setattr(evidence,'evidence_bundle',lambda *a,**kw:{'status':'no_evidence','documents':[]})
    monkeypatch.setattr(service.app.state,'generator',SimpleNamespace(checkpoint_sha256='a'*64,
        answer=lambda q,d:{'status':'no_evidence','answer':'Chưa có bằng chứng','sources':[]}))
    response=client.post('/internal/answer',headers=headers(),json={'question':'Unknown taxon','decoding':'raw'})
    assert response.status_code==200
    data=response.json()
    assert data['status']=='insufficient_evidence' and data['citation_numbers_valid'] is True
    assert data['answer_origin']=='evidence_policy' and data['model_inference_executed'] is False


def test_raw_no_evidence_preserves_backend_contract(client,monkeypatch):
    from stac_bot import evidence
    monkeypatch.setattr(evidence,'evidence_bundle',lambda *a,**kw:{'status':'no_evidence','documents':[]})
    monkeypatch.setattr(service.app.state,'generator',SimpleNamespace(checkpoint_sha256='a'*64,
        answer=lambda q,d:{'status':'no_evidence','answer':'Chưa có bằng chứng','sources':[]}))
    response=client.post('/internal/answer',headers=headers(),json={'question':'Unknown taxon','decoding':'raw'})
    assert response.status_code==200
    data=response.json()
    assert data['status']=='insufficient_evidence' and data['citation_numbers_valid'] is True
    assert data['answer_origin']=='evidence_policy' and data['model_inference_executed'] is False


def test_statistics_does_not_invoke_model(client,monkeypatch):
    monkeypatch.setattr(respond,'database_statistics',lambda:{'status':'generated','answer':'12 hồ sơ [1]',
        'answer_origin':'database_query','sources':[],'citation_numbers_valid':True,'model_inference_executed':False})
    data=client.post('/internal/answer',headers=headers(),json={'question':'Có bao nhiêu loài trong CSDL?'}).json()
    assert data['answer_origin']=='database_query' and not data['model_inference_executed']


def test_followup_subject_is_carried_only_with_explicit_anaphora(client,monkeypatch):
    match={'table':'plant_db_vn','species_id':'123'};seen=[]
    monkeypatch.setattr(retrieval,'resolve_species',lambda q:{'status':'resolved','matches':[match]} if q=='Tên cây trước' else {'status':'not_found','matches':[]})
    def answer(p):
        seen.append((p.source_table,p.species_id))
        return {'status':'insufficient_evidence','answer':'Chưa có nguồn','sources':[],'answer_origin':'evidence_policy','citation_numbers_valid':True}
    monkeypatch.setattr(service,'ask',answer)
    for q in ('Loài này có sinh cảnh gì?','Loài hoàn toàn khác có sinh cảnh gì?'):
        assert client.post('/internal/answer',headers=headers(),json={'question':q,'history':['Tên cây trước']}).status_code==200
    assert seen==[('plant_db_vn','123'),(None,None)]


def test_question_about_species_linked_gee_ignores_an_active_rectangle(client, monkeypatch):
    seen = []
    match = {'table': 'plant_db_vn', 'species_id': 'tra'}
    monkeypatch.setattr(retrieval, 'resolve_species', lambda q: {'status': 'resolved', 'matches': [match]}
                        if 'Tra làm chiếu' in q else {'status': 'not_found', 'matches': []})

    def answer(p):
        seen.append(p)
        return {'status': 'generated', 'answer': 'Nguồn GEE', 'sources': []}

    monkeypatch.setattr(service, 'ask', answer)
    area = {'kind': 'area', 'south': 10.3, 'north': 10.4, 'west': 106.2, 'east': 106.3,
            'period': {'start': '2023-01-01', 'end': '2024-01-01'}}
    explicit = {'entity_id': 'species:plant_db_vn:old', 'map_selection': area}
    general = 'Độ ẩm đất tại vùng GEE liên kết với điểm ghi nhận cây Tra làm chiếu là bao nhiêu?'
    assert client.post('/internal/answer', headers=headers(), json={**explicit, 'question': general}).status_code == 200
    followup = 'Độ ẩm đất tại vùng GEE liên kết với điểm ghi nhận của loài này là bao nhiêu?'
    remembered = {'entity_id': 'species:plant_db_vn:tra', 'map_selection': area}
    assert client.post('/internal/answer', headers=headers(), json={
        'question': followup, 'conversation_context': remembered}).status_code == 200
    assert client.post('/internal/answer', headers=headers(), json={
        'question': 'Độ ẩm đất ở vùng khoanh là bao nhiêu?', 'conversation_context': remembered}).status_code == 200
    assert seen[0].map_selection is None and seen[0].species_id is None
    assert seen[1].map_selection is None and seen[1].species_id == 'tra'
    assert seen[2].map_selection.kind == 'area' and seen[2].species_id == 'tra'
