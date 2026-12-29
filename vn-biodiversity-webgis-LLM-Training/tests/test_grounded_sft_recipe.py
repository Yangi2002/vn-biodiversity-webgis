from datetime import date

from stac_bot.assistant_context import measurement_evidence, measurement_record
from stac_bot.grounded_answer import PROMPT_STYLE, validate_draft
from stac_bot.quality import EarlyStop, compare_grounded, generation_metrics
from stac_bot.train import render_prompt


def test_actual_zero_and_missing_are_distinct_and_scope_is_literal():
    first, last = date(2024,6,1), date(2024,7,1)
    source = ('dynamic_world','https://developers.google.com/earth-engine/datasets/catalog/GOOGLE_DYNAMICWORLD_V1')
    record = ('local','fraction_water',0.0,'fraction_of_confident_valid_pixels',first,last,*source,
              'available','original_aoi_reduction','run','evidence')
    metric = measurement_record(record,'Vùng 1')
    assert metric['value']==0
    assert measurement_record(record[:8]+('missing',)+record[9:],'Vùng 1') is None
    [doc] = measurement_evidence([metric],'area')
    assert 'giao với vùng khoanh' in doc['content']
    assert '0 %' in doc['content']
    assert doc['measurement_records'][0]['evidence_id']=='evidence'


def test_grounded_prompt_and_gate_require_named_evidence_and_finished_generation():
    answer = 'Nhiệt độ không khí ghi nhận 26,93 °C. [1]'
    doc = {'number':1,'group':'environment','document_id':'reading',
           'content':'Nhiệt độ không khí ghi nhận 26,93 °C.'}
    row = {'example_id':'g:1','answer':answer,'question':'Nhiệt độ bao nhiêu?','evidence':[doc],
           'kind':'grounded_environment','prompt_style':PROMPT_STYLE,'required_sources':['reading']}
    assert 'Số liệu theo vùng và kỳ' in render_prompt(row['question'],[doc],PROMPT_STYLE)
    assert validate_draft({'answer':answer,'sources':[doc],'finish_reason':'token_limit'})=='incomplete_generation'
    before = generation_metrics(['Nhiệt độ không khí ghi nhận 26,39 °C. [1]'],[row],['eos'])
    after = generation_metrics([answer],[row],['eos'])
    assert EarlyStop(before).observe(after,1)['improved']
    assert not compare_grounded(after,before)['safe']


def test_claim_cannot_drop_a_qualifier_from_its_source_sentence():
    source = {'number': 1, 'document_id': 'scope', 'content':
              'Chưa xác nhận loài xuất hiện tại đây. Các bản ghi chỉ thuộc vùng lân cận.'}
    draft = {'sources': [source], 'finish_reason': 'eos'}
    assert validate_draft({**draft, 'answer': 'Loài xuất hiện tại đây. [1]'}) == (
        'claim_not_supported_by_cited_evidence'
    )
    assert validate_draft({**draft, 'answer': 'Các bản ghi chỉ thuộc vùng lân cận. [1]'}) is None
    source['content'] = 'Các bản ghi chỉ thuộc vùng lân cận...'
    assert validate_draft({**draft, 'answer': 'Các bản ghi chỉ thuộc vùng lân cận... [1]'}) is None
