import pytest

from stac_bot.source_copy import CopyCase, CopyInput
from stac_bot.source_copy_generation import generation_input, score_generated


def test_conditioning_contains_evidence_and_value_without_prefilling_generated_text():
    request=CopyInput('Mã GBIF nào được ghi trong nguồn?',(
        ('H101','Mã taxon theo GBIF là 5276029.'),('H102','Mã taxon theo GBIF là 9.')))
    prompt,sources=generation_input(request,0,'5276029')
    assert prompt.endswith('Trả lời:')
    assert 'Giá trị tìm được trong nguồn [1]: 5276029.' in prompt
    assert sources[0]['content']==request.sources[0][1]
    assert 'GBIF là 9.' not in prompt
    with pytest.raises(ValueError):
        generation_input(request,0,'123456')


def test_native_scoring_needs_complete_claim_from_the_correct_source():
    text='Nhiệt độ ghi nhận 26,5 °C từ 2024-01-01 đến trước 2024-02-01.'
    request=CopyInput('Nhiệt độ trong kỳ là bao nhiêu?',(('H101',text),))
    case=CopyCase(request,0,'26,5','environment','fixture',('gee',))
    _,sources=generation_input(request,0,'26,5')
    assert score_generated(case,0,text+' [1]',sources,'eos') is None
    assert score_generated(case,0,'Nhiệt độ ghi nhận 26,5. [1]',sources,'eos')=='claim_not_supported_by_cited_evidence'
    assert score_generated(case,0,text+' [1]',sources,'token_limit')=='incomplete_generation'
    assert score_generated(case,1,text+' [1]',sources,'eos')=='wrong_source_selected'
