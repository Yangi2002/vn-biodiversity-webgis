from types import SimpleNamespace

from stac_bot.source_choice import scoped_reply


def reading(text, region, *, period='2024-06-01', end='2024-07-01'):
    return {'document_id':region+period,'group':'environment','variable_key':'air_temperature_c',
            'source_name':'ERA5-Land','content':text,'measurement_records':[{
                'period_start':period,'period_end':end,'region_key':region,
                'spatial_support':'original_aoi_reduction'}]}


def test_readings_at_different_scopes_remain_separate():
    sources=[reading('Nhiệt độ không khí trong vùng thứ nhất là 27 °C.','a'),
             reading('Nhiệt độ không khí trong vùng thứ hai là 29 °C.','b')]
    reply=scoped_reply(SimpleNamespace(), 'Nhiệt độ ở hai vùng?', sources, {},
                       required_variables=('air_temperature_c',))
    assert [doc['number'] for doc in reply['sources']]==[1,2]
    assert '[1]' in reply['answer'] and '[2]' in reply['answer']
    assert reply['answer_origin']=='evidence_policy'


def test_scoped_reply_rejects_unverified_or_missing_claim():
    fallback={'answer':'Chưa có bằng chứng phù hợp.'}
    source=reading('Nhiệt độ trong vùng là 26 °C.','a')
    assert scoped_reply(SimpleNamespace(),'Độ ẩm?', [source], fallback,
                        required_variables=('soil_water_0_7cm',))==fallback
    assert scoped_reply(SimpleNamespace(),'Nhiệt độ?', [reading('Số đo này [9] là 26 °C.','a')],
                        fallback)==fallback
