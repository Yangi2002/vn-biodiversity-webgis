from stac_bot import place_evidence, service, sources
from stac_bot.assistant_context import environmental_intent


def test_named_regions_use_the_same_geometry_as_the_webgis():
    for question in ('cho thông tin các loài nào phổ biến nhất tại Vĩnh Long?',
                     'cho thông tin về vùng Vĩnh Long?',
                     'sinh thái Vĩnh Long có gì?',
                     'Vĩnh Long có bao nhiêu loài?'):
        assert place_evidence.resolve_place(question)['key']=='VN49'
    assert not place_evidence.resolve_place('bao nhiêu loài sinh vật tại Việt Nam?')


def test_rank_reports_occurrence_frequency_and_provenance(monkeypatch):
    monkeypatch.setattr(place_evidence,'place_occurrences',lambda *args: (
        41,19,'1927','2025',[{'species_key':'2','name':'Species sample','records':7}],[]))
    place=place_evidence.resolve_place('Vĩnh Long có bao nhiêu loài?')
    answer,scope=place_evidence.place_reply(place,rank=True)
    assert scope['record_count']==41 and scope['species_count']==19
    assert 'Species sample · 7 bản ghi [3]' in answer['answer']
    assert answer['sources'][2]['source_url']=='https://www.gbif.org/species/2'
    assert 'công sức khảo sát' in answer['answer']


def test_grow_condition_retains_subject_and_routes_to_environment():
    question='cho thông tin về cây đó thường phát triển tốt ra sao?'
    assert service.followup_question(question)
    assert 'soil_water_0_7cm' in environmental_intent(question)
    assert not service.followup_question('cho thông tin về cây Ba bét lông')


def test_providers_are_selected_on_demand(monkeypatch):
    monkeypatch.setenv('STAC_API_FALLBACK_SOURCES','gbif,europepmc,crossref,iucn')
    monkeypatch.delenv('IUCN_API_TOKEN',raising=False)
    bundle={'species':{'evidence':[{'content':'narrative'}]},'documents':[]}
    assert sources.fallback_providers('Cho tôi thông tin loài',bundle)==[]
    assert sources.fallback_providers('Có bài báo nào nghiên cứu loài này?',bundle)==['europepmc','crossref']
    bundle['documents'].append({'source_name':'Europe PMC'})
    assert sources.fallback_providers('Có bài báo nào nghiên cứu loài này?',bundle)==[]
    assert sources.fallback_providers('Tra từ GBIF',bundle)==['gbif']
