from types import SimpleNamespace

import torch

from stac_bot.source_copy import (
    CopyCase, CopyInput, case_target, decode_span, encode_input, evaluate_pointer, make_cases, typed_spans,
)


def test_copy_decoder_never_spans_two_sources():
    scores=torch.tensor([[9.,0.],[0.,1.],[1.,9.],[0.,0.]])
    lo,hi=decode_span(scores,[0,0,1,1])
    assert (lo,hi)==(0,1)


def test_copy_input_contains_no_supervised_value_or_source_index():
    class Characters:
        def encode(self,text):
            return SimpleNamespace(ids=list(map(ord,text)),offsets=[(i,i+1) for i in range(len(text))])

    request=CopyInput('Chỉ dùng hồ sơ H512. Mã taxon là gì?',
                      (('H709','Mã taxon là 184.'),('H512','Mã taxon là 815.')))
    _,_,references,offsets,hints=encode_input(request,Characters(),512)
    assert all(hint[0]==float(ref==1) for hint,ref in zip(hints,references,strict=True))
    first=CopyCase(request,1,'815','external','one',('x','y'))
    second=CopyCase(request,0,'184','external','two',('x','y'))
    assert case_target(first,references,offsets)!=case_target(second,references,offsets)


def test_source_swap_pairs_keep_the_question_and_keep_distractors_fixed():
    def row(i,value,pair):
        return {'example_id':str(i),'pair_id':str(pair),'question':'Mã taxon GBIF là gì?',
                'quality_axis':'external','evidence':[{'document_id':str(i),'content':f'Mã taxon GBIF là {value}.',
                                                  'key':f'gbif:taxon:{value}'}]}

    source=[row(i,103+i,i//2) for i in range(12)]
    cases=make_cases(source,per_axis=2,seed=1,excluded_facts={('external','103')})
    assert len(cases)==4
    for first,second in zip(cases[::2],cases[1::2],strict=True):
        assert first.request.question==second.request.question and first.expected!=second.expected
        assert set(first.source_ids)-{first.source_ids[first.source_index]}==(
            set(second.source_ids)-{second.source_ids[second.source_index]})
        assert '103' not in {first.expected,second.expected}


def test_copy_of_same_value_from_wrong_source_is_not_a_pass():
    request=CopyInput('Mã taxon?',(('H700','801'),('H701','801')))
    case=CopyCase(request,1,'801','external','one',('wrong','right'))
    head=lambda features:torch.tensor([[10.,10.],[0.,0.]])
    report=evaluate_pointer(head,[(case,torch.zeros(2,6),[0,1],[(0,3),(0,3)],None)])
    assert report['correct']==0
    assert report['predictions'][0]['copied']=='801'


def test_typed_spans_allow_complete_values_and_keep_dates_out_of_numeric_choices():
    text='NDVI 0,01228 từ 2024-04-01 đến trước 2024-05-01.'
    request=CopyInput('NDVI ở kỳ ghi trong nguồn là bao nhiêu?',(('H515',text),))
    offsets=[(i,i+1) for i in range(len(text))]
    spans=typed_spans(request,[0]*len(offsets),offsets)
    assert [text[offsets[a][0]:offsets[b][1]] for a,b in spans]==['0,01228']


def test_typed_spans_never_offer_an_incomplete_latin_name_or_identifier():
    for field,text,expected in (
        ('Tên khoa học của loài là gì?', 'Tên khoa học là Teinopalpus aureus.', 'Teinopalpus aureus'),
        ('Mã taxon GBIF là gì?', 'Mã taxon theo GBIF là 8085569.', '8085569'),
    ):
        request=CopyInput(field,(('H312',text),))
        offsets=[(i,i+1) for i in range(len(text))]
        spans=typed_spans(request,[0]*len(offsets),offsets)
        assert [text[offsets[a][0]:offsets[b][1]] for a,b in spans]==[expected]
