from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from stac_bot import service,rag,retrieval,sources,evidence


@pytest.fixture(autouse=True)
def no_database_area_lookup(monkeypatch):
    monkeypatch.setattr(evidence,'area_evidence',lambda question:{'matches':[],'documents':[],'truncated':False})
    monkeypatch.setattr(retrieval,'redlist_documents',lambda question:{'documents':[],'truncated':False})


def test_service_passes_evidence_and_requires_complete_region_time(monkeypatch):
    monkeypatch.setattr(rag,'search',lambda question,limit:{'evidence':[{'document_id':'a','content':'Nguồn.'}],'strategy':'keyword'})
    monkeypatch.setattr(rag,'environment',lambda region,start,end:{'records':[],'region_key':region})
    monkeypatch.setattr(retrieval,'resolve_species',lambda question:{'status':'not_found','matches':[]})
    monkeypatch.setattr(service.app.state,'generator',SimpleNamespace(answer=lambda q,docs:{'status':'generated','sources':docs}),raising=False)
    out=service.ask(service.Ask(question='Báo gấm?',region_key='x',start='2024-01-01',end='2024-02-01',decoding='raw'))
    assert out['retrieval_strategy']=='structured_only' and len(out['sources'])==0 and out['environment'][0]['region_key']=='x'
    with pytest.raises(HTTPException):service.ask(service.Ask(question='q',region_key='x'))


def test_service_returns_candidates_instead_of_choosing_ambiguous_species(monkeypatch):
    monkeypatch.setattr(retrieval,'resolve_species',lambda question:{'status':'ambiguous','matches':[{'species_id':'1'},{'species_id':'2'}]})
    result=service.ask(service.Ask(question='Báo gấm?'))
    assert result['status']=='ambiguous_species' and len(result['candidates'])==2


def test_external_api_is_used_only_for_explicit_fallback_when_local_is_empty(monkeypatch):
    monkeypatch.setattr(retrieval,'resolve_species',lambda question:{'status':'not_found','matches':[]})
    monkeypatch.setattr(rag,'search',lambda question,limit:{'evidence':[],'strategy':'keyword'})
    calls=[]
    monkeypatch.setattr(sources,'lookup',lambda source,name:calls.append((source,name)) or {'source':source,'data':{}})
    monkeypatch.setattr(service.app.state,'generator',SimpleNamespace(answer=lambda q,docs:{'status':'no_evidence','sources':docs}),raising=False)
    with pytest.raises(HTTPException):service.ask(service.Ask(question='q',fallback_source='gbif',fallback_name='A b'))
    assert not calls
    calls.clear();service.ask(service.Ask(question='q',decoding='raw'))
    assert not calls


def test_environment_request_reports_both_missing_variables_without_species_excerpt(monkeypatch):
    from stac_bot import gee_spatial
    monkeypatch.setattr(gee_spatial, 'nearby_measurements', lambda *args: [])
    monkeypatch.setattr(evidence,'evidence_bundle',lambda *args,**kwargs:{
        'status':'evidence_ready',
        'species':{'id':'plant_db_vn:PLANT-VN-00070','status':'found'},
        'linked_regions':{'coordinate_count':75,'covered_count':0,'gee_regions':[]},
        'documents':[{'document_id':'record:sinh_hoc_sinh_thai','entity_id':'species:plant_db_vn:PLANT-VN-00070',
                      'content':'Hồ sơ cũng liệt kê các hợp chất Quassinoid.'}],
    })
    monkeypatch.setattr(service.app.state,'generator',SimpleNamespace(tokenizer=None),raising=False)
    reply=service.ask(service.Ask(question='Cho độ ẩm và nvdi của cây Bá Bệnh, hiển thị bản đồ luôn?'))
    assert reply['environmental_context']['missing']==['Độ ẩm tương đối không khí','Chỉ số NDVI']
    assert 'Kho chưa có số đo' in reply['answer'] and 'GEE' not in reply['answer']
    assert 'Quassinoid' not in reply['answer']
    assert not reply['sources'] and not reply['environmental_metrics']


def test_named_reserve_takes_precedence_over_province_and_species_wide_ndvi(monkeypatch):
    from stac_bot import reserve_scope

    area = {'id': 'reserve1', 'table': 'nature_reserves', 'name': 'Khu bảo tồn ở Vĩnh Long',
            'source_url': 'https://example.org/reserve1'}
    species = {'id': 'plant_db_vn:1', 'common_name': 'Cây mẫu', 'scientific_name': 'Plantus example',
               'source_url': 'https://example.org/profile1'}
    monkeypatch.setattr(evidence, 'evidence_bundle', lambda *args, **kwargs: {
        'status': 'evidence_ready', 'areas': [area], 'species': species, 'documents': [],
        'linked_regions': {'gee_regions': ['outside']},
    })
    monkeypatch.setattr(reserve_scope, 'reserve_scope', lambda area, species: {
        'kind': 'reserve', 'label': area['name'], 'reserve_id': area['id'], 'species_id': species['id'],
        'record_count': 2, 'occurrence_ids': [101, 102], 'gee_regions': [], 'anchor_regions': [],
        'region_occurrences': {},
    })
    reply = service.ask(service.Ask(question='NDVI của Cây mẫu ở Khu bảo tồn ở Vĩnh Long tháng 6 năm 2024?'))
    assert reply['answer_origin'] == 'database_query'
    assert reply['environmental_context']['missing'] == ['Chỉ số NDVI']
    assert '2 bản ghi GBIF' in reply['answer']
    assert '2024-06-01 đến trước 2024-07-01' in reply['answer']
    assert not reply['environmental_metrics']
    assert [doc['number'] for doc in reply['sources']] == [1, 2, 3]
    assert reply['sources'][1]['provenance']['occurrence_ids'] == [101, 102]


def test_reserve_measurement_carries_the_species_occurrence_and_gee_keys(monkeypatch):
    from stac_bot import assistant_context, reserve_scope

    area = {'id': 'reserve1', 'table': 'nature_reserves', 'name': 'Khu bảo tồn Mẫu'}
    species = {'id': 'plant_db_vn:1', 'scientific_name': 'Plantus example'}
    scope = {'kind': 'reserve', 'label': area['name'], 'reserve_id': area['id'], 'species_id': species['id'],
             'record_count': 1, 'occurrence_ids': [101], 'gee_regions': ['inside'], 'anchor_regions': [],
             'region_occurrences': {'inside': [101]}}
    monkeypatch.setattr(reserve_scope, 'reserve_scope', lambda area, species: scope)
    metric = {'variable': 'ndvi', 'label': 'Chỉ số NDVI', 'unit': '', 'value': 0.0,
              'period_start': '2024-06-01', 'period_end': '2024-07-01', 'region_key': 'inside',
              'source_name': 'sentinel2', 'source_url': 'https://example.org/gee', 'availability': 'available',
              'run_id': 'run1', 'evidence_id': 'gee1'}
    monkeypatch.setattr(assistant_context, 'environmental_context', lambda *args, **kwargs: (
        {'message': 'Kỳ đo theo nguồn.', 'missing': []}, [metric]))
    result = reserve_scope.answer_in_reserve('NDVI tháng 6?', {'areas': [area], 'species': species})
    doc = result['sources'][-1]
    assert 'ghi nhận 0 từ 2024-06-01 đến trước 2024-07-01. [2]' in result['answer']
    assert doc['measurement_records'][0]['evidence_id'] == 'gee1'
    assert doc['provenance']['region_occurrences'] == {'inside': [101]}
