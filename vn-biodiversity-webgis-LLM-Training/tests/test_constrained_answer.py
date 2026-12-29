from stac_bot.constrained_answer import continuations, decode_choices


def test_constrained_answer_keeps_the_entire_measurement_and_source():
    doc={'number':1,'document_id':'gee-one',
         'content':'Tại vùng khảo sát, NDVI ghi nhận 0,124 từ 2024-01-01 đến trước 2024-02-01.'}
    result=continuations(doc,'0,124',measurement=True)
    assert result==[doc['content']+' [1]']
    assert not continuations(doc,'0,12',measurement=True)
    assert decode_choices(None,'prompt',result)==result[0]


def test_no_legal_source_continuation_produces_no_answer():
    source={'number':1,'document_id':'taxon-one','content':'Tên khoa học của loài là Acacia confusa.'}
    assert decode_choices(None,'prompt',continuations(source,'Acacia mangium'))==''
