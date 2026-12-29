from types import SimpleNamespace

from stac_bot.evidence_facts import FactContrast, fact_pattern, prepare_contrast, sequence_contrast_loss
from stac_bot.quality import generation_metrics
from stac_bot.sft_training import training_order


class CharacterTokenizer:
    def encode(self,text):
        return SimpleNamespace(ids=list(map(ord,text)),offsets=[(i,i+1) for i in range(len(text))])

    def token_to_id(self,name):
        return 1


def encode_answer(answer):
    tokens=list(map(ord,' '+answer))+[1]
    return {'input_ids':[2,3]+tokens[:-1],'labels':[-100]+tokens}


def test_taxon_swap_scores_id_not_the_alternative_scientific_name():
    source='GBIF đối chiếu Senna alata với mã taxon 123.'
    answer=source+' [1]'
    row={'answer':answer,'quality_axis':'external',
         'evidence':[{'content':source,'key':'gbif:taxon:123'}],
         'contrast_answer':'GBIF đối chiếu Senna tora với mã taxon 124. [1]',
         'contrast_fact':{'value':'123','alternative':'124'}}
    spec=prepare_contrast(encode_answer(answer),row,CharacterTokenizer())
    assert ''.join(chr(t) for _,t in spec.positive)=='3.'
    assert ''.join(chr(t) for _,t in spec.negative)=='4.'
    assert 'Senna alata' in ''.join(chr(t) for t in spec.negative_ids[2:])


def test_numeric_prefix_scores_word_boundary_against_continued_value():
    source='Tỷ lệ mặt nước ghi nhận 0 % trong kỳ.'
    answer=source+' [1]'
    row={'answer':answer,'quality_axis':'environment',
         'evidence':[{'content':source,'measurement_records':[{'value':0.0}]}],
         'contrast_fact':{'value':'0','alternative':'0,01228'}}
    spec=prepare_contrast(encode_answer(answer),row,CharacterTokenizer())
    assert ''.join(chr(t) for _,t in spec.positive)==' '
    assert ''.join(chr(t) for _,t in spec.negative)==',01228 '
    assert not fact_pattern('0').search('0,01228')
    assert not fact_pattern('0,47').search('0,4748')
    assert fact_pattern('0,47').search('Giá trị 0,47.')


def test_scientific_name_swap_keeps_the_vietnamese_common_name():
    content = 'Ong telenomus biborus có tên khoa học là Telenomus biborus.'
    row = {'answer': content + ' [1]', 'quality_axis': 'profile',
           'evidence': [{'content': content, 'identity_fields': {'scientific_name': 'Telenomus biborus'}}],
           'contrast_fact': {'value': 'Telenomus biborus', 'alternative': 'Calvisia kneubuehleri'}}
    contrast = prepare_contrast(encode_answer(row['answer']), row, CharacterTokenizer())
    assert ''.join(chr(token) for token in contrast.negative_ids[2:]).startswith(
        ' Ong telenomus biborus có tên khoa học là Calvisia kneubuehleri'
    )


def test_grounding_requires_the_requested_fact_even_if_other_claim_is_cited():
    extra='Hồ sơ GBIF có ghi tên khoa học.'
    row={'example_id':'one','kind':'verified_external_swap','prompt_style':'grounded_assistant_v1',
         'question':'Mã taxon là gì?','answer':'Mã taxon theo GBIF là 123. [1]',
         'required_sources':['gbif:taxon:123'],'contrast_fact':{'value':'123','alternative':'124'},
         'evidence':[{'document_id':'gbif:taxon:123','number':1,
                      'content':extra+' Mã taxon theo GBIF là 123.'}]}
    wrong=generation_metrics([extra+' [1]'],[row],['eos'])
    assert wrong['grounded_cases'][0]['reason']=='missing_requested_fact'
    assert generation_metrics([row['answer']],[row],['eos'])['grounded_total_passes']==1


def test_sequence_loss_trains_all_fact_tokens_without_training_earlier_prose():
    import torch

    class ToyModel(torch.nn.Module):
        config=SimpleNamespace(context_length=6)

        def __init__(self):
            super().__init__()
            self.scores=torch.nn.Parameter(torch.zeros((1,5,8)))

        def forward(self,ids):
            return self.scores,None

    model=ToyModel()
    correct=torch.zeros((1,5,8),requires_grad=True)
    spec=FactContrast(((2,3),(3,4)),(1,1,1,1,1),((2,5),(3,6),(4,7)))
    loss,_=sequence_contrast_loss(model,correct,[spec],0)
    loss.backward()
    assert correct.grad[0,2,3]<0 and correct.grad[0,3,4]<0
    assert model.scores.grad[0,2,5]>0 and model.scores.grad[0,4,7]>0
    assert not correct.grad[0,:2].any() and not model.scores.grad[0,:2].any()


def test_pair_members_always_in_the_same_even_optimizer_batch():
    rows=[{}, {'pair_id':'one','contrast_fact':True}, {},
          {'pair_id':'two','contrast_fact':True}, {'pair_id':'one','contrast_fact':True},
          {}, {'pair_id':'two','contrast_fact':True}]
    for epoch in range(5):
        order=training_order(rows,epoch,paired=True)
        assert sorted(order)==list(range(len(rows)))
        for i,j in ((1,4),(3,6)):
            assert order.index(i)//2==order.index(j)//2
