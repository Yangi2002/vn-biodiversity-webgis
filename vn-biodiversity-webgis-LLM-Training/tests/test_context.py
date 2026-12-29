from types import SimpleNamespace
from stac_bot.context import pack
from stac_bot.research_eval import support


def tokenizer():return SimpleNamespace(encode=lambda text:SimpleNamespace(ids=text.split()))


def test_question_field_beats_unrelated_identity_and_occurrences():
    docs=[{'document_id':'species:1:identity','content':'Tên loài là X.'},
          {'document_id':'species:1:phan_bo','content':'Loài này phân bố tại Việt Nam.'},
          {'document_id':'species:1:sinh_hoc_sinh_thai','content':'Loài sống trong rừng.'}]
    result,_=pack('Thông tin phân bố của loài X?',docs,tokenizer(),context=45,budget=10)
    assert result[0]['document_id']=='species:1:phan_bo'


def test_gee_variable_priority_preserves_number_and_static_scope():
    docs=[{'document_id':'rain','variable':'rain','region_key':'VN','content':'rain: 80 mm.'},
          {'document_id':'ndvi','variable':'ndvi','region_key':'VN','content':'ndvi: 0.25 1.','value':0.25,'unit':'1','availability':'available','static_reference':True,'reference_start':'2000','reference_end':'2021'}]
    result,_=pack('ndvi tại vùng VN?',docs,tokenizer(),context=100,budget=10)
    assert result[0]['document_id']=='ndvi' and '0.25' in result[0]['content']
    assert 'True' in result[0]['content'] and '2021' in result[0]['content']


def test_long_source_excerpt_is_a_real_complete_sentence():
    text='word '*130+'. A short complete source sentence with enough words for the model.'
    result,_=pack('Question',[{'document_id':'a','content':text}],tokenizer(),context=70,budget=10)
    assert len(result)==1 and result[0]['content'] in text
    assert text[result[0]['excerpt_start']:result[0]['excerpt_end']]==result[0]['content']
    assert result[0]['original_content']==text


def test_redlist_structured_scoring_rejects_wrong_category():
    gold=[{'source_field':'redlist_category','source_table':'vnredlist_profiles','content':'Phân hạng trong hồ sơ Sách đỏ Việt Nam của Alpha one: EN.','source_url':'https://example.org/a','published_year':'2023'}]
    doc={'source_name':'vnredlist_profiles','content':'Hồ sơ Alpha one: phân hạng EN, tiêu chí A2, năm 2023; phương pháp exact.','source_url':'https://example.org/a'}
    assert support(gold,[doc])==[1]
    doc['content']=doc['content'].replace('EN','VU')
    assert support(gold,[doc])==[None]
