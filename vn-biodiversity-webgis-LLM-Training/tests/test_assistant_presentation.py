from stac_bot.grounded_answer import generate_with_evidence, validate_draft
from stac_bot.presentation import display_intent, inherit_display


def test_environment_period_accepts_a_bare_year_and_a_month_without_year():
    from datetime import date
    from stac_bot.assistant_context import requested_month, requested_period

    assert requested_period('NDVI của Tra làm chiếu 2023?') == (date(2023, 1, 1), date(2024, 1, 1))
    assert requested_period('Nhiệt độ trong tháng 6?') == (None, None)
    assert requested_month('Nhiệt độ trong tháng 6?') == 6


def test_nearby_measurement_carries_its_own_spatial_label(monkeypatch):
    from datetime import date
    from stac_bot.assistant_context import environmental_context, measurement_evidence
    from stac_bot import gee_spatial

    first, last = date(2024, 12, 1), date(2025, 1, 1)
    calls = []

    def nearby(table, species, variables, start, end, point):
        calls.append((table, species, variables, start, end, point))
        return [('region', 'ndvi', 0.0, '', first, last, 'sentinel2', 'https://example.org/ndvi',
                 'available', 'original_aoi_reduction', 'run', 'record', 22.2)]

    monkeypatch.setattr(gee_spatial, 'nearby_measurements', nearby)
    bundle = {'species': {'status': 'found', 'id': 'plant_db_vn:1'}, 'linked_regions': {'coordinate_count': 3}}
    point_scope = ({'kind': 'point', 'period_start': first.isoformat(), 'period_end': last.isoformat(),
                    'occurrence_key': '123'}, [])
    context, metrics = environmental_context('NDVI và độ ẩm không khí?', bundle, map_scope=point_scope)
    assert calls == [('plant_db_vn', '1', ['relative_humidity_pct', 'ndvi'], first, last, '123')]
    assert context['missing'] == ['Độ ẩm tương đối không khí']
    assert metrics[0]['distance_m'] == 22 and metrics[0]['value'] == 0
    assert 'vùng đo GEE lân cận' in measurement_evidence(metrics)[0]['content']
    assert 'GEE' not in context['message']
    assert 'GEE' not in measurement_evidence(metrics, show_engine=False)[0]['content']
    named, _ = environmental_context('Theo GEE, NDVI và độ ẩm không khí?', bundle, map_scope=point_scope)
    assert 'Vùng đo GEE' in named['message']
    _, area_metrics = environmental_context('NDVI?', bundle, map_scope=({**point_scope[0], 'kind': 'area'}, []))
    assert not area_metrics and len(calls) == 2


def test_text_only_phrase_does_not_change_species_query():
    question, presentation = display_intent(
        'cho thông tin con Ba ba nam bộ nhưng không cần hiện thị bản đồ hay hình ảnh chỉ cần text?'
    )
    assert question == 'cho thông tin con Ba ba nam bộ'
    assert presentation == {'text_only': True, 'show_map': False, 'show_media': False}
    assert display_intent('Nhiệt độ ở điểm này, không cần bản đồ')[1]['show_media']
    assert display_intent('Có hình ảnh và bản đồ Ba ba Nam Bộ không?')[1]['show_map']
    assert not display_intent('Cho thông tin Ba ba Nam Bộ, đừng hiển thị ảnh')[1]['show_media']


def test_no_images_or_coordinates_also_suppresses_maps():
    question, flags=display_intent(
        'cho thông tin về loài thực vật Ba bét lông? không cần cho hình ảnh và tọa độ?')
    assert question=='cho thông tin về loài thực vật Ba bét lông'
    assert not flags['show_media'] and not flags['show_map']
    _,default=display_intent('cho thông tin về cây đó thường phát triển tốt ra sao?')
    assert inherit_display('cho thông tin về cây đó thường phát triển tốt ra sao?',default,flags)==flags
    restored=inherit_display('cho xem ảnh của cây này',default,flags)
    assert restored['show_media'] and not restored['show_map']


def test_visual_lists_choose_only_requested_sections_and_preserve_subject():
    question, flags = display_intent('Chỉ cho hình và thông tin về Nhái cây sần staylor')
    assert question == 'thông tin về Nhái cây sần staylor'
    assert flags['show_media'] and not flags['show_map'] and flags.get('show_text', True)
    question, flags = display_intent('Chỉ cho bản đồ ghi nhận của Nhái cây sần staylor')
    assert 'Nhái cây sần staylor' in question
    assert flags['show_map'] and not flags['show_media'] and flags['show_text'] is False
    _, full = display_intent('Cho thông tin chi tiết đầy đủ về Nhái cây sần staylor')
    assert inherit_display('Cho thông tin chi tiết đầy đủ', full, flags) == full


def test_native_draft_must_cite_and_cover_requested_environment():
    document = {'number': 1, 'group': 'environment', 'content': 'Nhiệt độ không khí ghi nhận 26,93 °C.'}
    supported = {'answer': 'Nhiệt độ không khí ghi nhận 26,93 °C. [1]', 'sources': [document],
                 'finish_reason': 'eos', 'prompt_tokens': 54}
    assert validate_draft(supported, ('environment',)) is None
    assert validate_draft({**supported, 'answer': 'Nhiệt độ không khí ghi nhận 29,63 °C. [1]'}) == (
        'claim_not_supported_by_cited_evidence'
    )
    assert validate_draft(supported, ('occurrence',)) == 'missing_requested_evidence_group'

    class Generator:
        def answer(self, question, documents, **options):
            return {**supported, 'answer': 'Loài sống tốt ở 26,93 °C. [1]'}

    fallback = {'answer': supported['answer'], 'answer_origin': 'evidence_policy'}
    result = generate_with_evidence(Generator(), 'Nhiệt độ tại điểm này?', [document], fallback)
    assert result['answer'] == fallback['answer']
    assert result['answer_diagnostics']['native_attempted']
    assert result['answer_origin'] == 'evidence_policy'
