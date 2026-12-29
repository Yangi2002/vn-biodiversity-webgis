from stac_bot import evidence, rag, retrieval, sources
import pytest


@pytest.fixture(autouse=True)
def no_redlist_database(monkeypatch):
    monkeypatch.setattr(retrieval,'redlist_documents',lambda question:{'documents':[],'truncated':False})


def test_environment_is_not_silently_attributed_to_an_unlinked_species(monkeypatch):
    monkeypatch.setattr(retrieval,'resolve_species',lambda q:{'status':'resolved','matches':[{'table':'animal_db_vn','species_id':'1','scientific_name':'Example taxon'}]})
    monkeypatch.setattr(retrieval,'species_evidence',lambda t,i:{'status':'found','id':'animal_db_vn:1','scientific_name':'Example taxon','common_name':'X','evidence':[],'taxonomy':[],'conservation_labels':[],'vn_redlist_matches':[]})
    monkeypatch.setattr(retrieval,'species_occurrences',lambda t,i:{'records':[]})
    monkeypatch.setattr(retrieval,'species_regions',lambda t,i:{'gee_regions':[],'protected_areas':[]})
    monkeypatch.setattr(retrieval,'linked_species_documents',lambda t,i:[])
    monkeypatch.setattr(evidence,'area_evidence',lambda q:{'matches':[],'documents':[],'truncated':False})
    monkeypatch.setattr(rag,'search',lambda q,limit,entity_id=None:{'evidence':[],'strategy':'keyword'})
    record={'run_id':'run','evidence_id':'a','variable':'ndvi','value':None,'unit':'1','availability':'missing','missing_reason':'cloud','spatial_support':'area','period_start':'2024-01-01','period_end':'2024-02-01','static_reference':False,'source_id':'sentinel2','catalog_url':'https://example.org'}
    monkeypatch.setattr(rag,'environment',lambda r,s,e:{'region_key':r,'records':[record]})
    result=evidence.evidence_bundle('Example taxon',region_key='unlinked',start='2024-01-01',end='2024-02-01')
    assert any('chưa xác nhận' in warning for warning in result['warnings'])
    assert any('missing' in doc['content'] and 'cloud' in doc['content'] for doc in result['documents'])


def test_explicit_gbif_match_is_labeled_as_unverified(monkeypatch):
    monkeypatch.setattr(retrieval,'resolve_species',lambda q:{'status':'resolved','matches':[{'table':'animal_db_vn','species_id':'1','scientific_name':'Example taxon'}]})
    monkeypatch.setattr(retrieval,'species_evidence',lambda t,i:{'status':'found','id':'animal_db_vn:1','scientific_name':'Example taxon','common_name':'X','evidence':[],'taxonomy':[],'conservation_labels':[],'vn_redlist_matches':[]})
    monkeypatch.setattr(retrieval,'species_occurrences',lambda t,i:{'records':[]})
    monkeypatch.setattr(retrieval,'species_regions',lambda t,i:{'gee_regions':[],'protected_areas':[]})
    monkeypatch.setattr(retrieval,'linked_species_documents',lambda t,i:[])
    monkeypatch.setattr(evidence,'area_evidence',lambda q:{'matches':[],'documents':[],'truncated':False})
    monkeypatch.setattr(rag,'search',lambda q,limit,entity_id=None:{'evidence':[],'strategy':'keyword'})
    monkeypatch.setattr(sources,'lookup',lambda source,name:{'source':source,'request_url':'https://api.gbif.org/v1/species/match','data':{'usageKey':42,'scientificName':'Example taxon','matchType':'EXACT'}})
    result=evidence.evidence_bundle('Example taxon',api_source='gbif',api_name='Example taxon')
    doc=next(d for d in result['documents'] if d['source_name']=='GBIF API')
    assert doc['source_url']=='https://www.gbif.org/species/42'
    assert 'cần đối chiếu taxonomy' in doc['content'].casefold()


def test_multiple_providers_merge_same_doi_for_selected_species(monkeypatch):
    monkeypatch.setattr(retrieval,'resolve_species',lambda q:{'status':'resolved','matches':[{'table':'animal_db_vn','species_id':'1','scientific_name':'Example taxon'}]})
    monkeypatch.setattr(retrieval,'species_evidence',lambda t,i:{'status':'found','id':'animal_db_vn:1','scientific_name':'Example taxon','common_name':'X','evidence':[],'taxonomy':[],'conservation_labels':[],'vn_redlist_matches':[]})
    monkeypatch.setattr(retrieval,'species_occurrences',lambda t,i:{'records':[]})
    monkeypatch.setattr(retrieval,'species_regions',lambda t,i:{'gee_regions':[],'protected_areas':[]})
    monkeypatch.setattr(retrieval,'linked_species_documents',lambda t,i:[])
    monkeypatch.setattr(evidence,'area_evidence',lambda q:{'matches':[],'documents':[],'truncated':False})
    monkeypatch.setattr(rag,'search',lambda q,limit,entity_id=None:{'evidence':[],'strategy':'keyword'})
    def lookup(source,name):
        if source=='europepmc':data={'resultList':{'result':[{'id':'1','source':'MED','title':'Example taxon habitat','doi':'10.1234/X'}]}}
        else:data={'message':{'items':[{'title':['Example taxon habitat'],'DOI':'10.1234/x'}]}}
        return {'source':source,'request_url':'https://example.org','data':data}
    monkeypatch.setattr(sources,'lookup',lookup)
    result=evidence.evidence_bundle('Example taxon',api_source='europepmc,crossref',api_name='Example taxon')
    articles=[d for d in result['documents'] if d.get('doi')=='10.1234/x']
    assert len(articles)==1 and len(articles[0]['provenance'])==2
