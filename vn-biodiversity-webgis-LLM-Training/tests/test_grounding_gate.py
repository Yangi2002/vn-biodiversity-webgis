from stac_bot.grounding_gate import grade
from stac_bot.sft_training import contrast_loss, contrast_position


def test_grounding_threshold_requires_both_source_swaps_and_each_axis():
    examples=[]; predictions=[]
    for axis in ('profile','environment','external'):
        for i in range(2):
            row={'entity_id':axis,'question':'Q', 'answer':str(i),'quality_axis':axis,'pair_id':axis}
            examples.append(row)
            predictions.append({**row,'reference':str(i),'grounded':{'passed':True},'score':{'exact':True}})
    refusal={'entity_id':'no-source','question':'Q','answer':'Không đủ bằng chứng để trả lời.',
             'quality_axis':'refusal','should_abstain':True}
    examples.append(refusal)
    predictions.append({**refusal,'reference':refusal['answer'],'score':{'exact':True}})
    result={'predictions':predictions}
    assert grade(examples,result)['passed']
    predictions[1]['grounded']['passed']=False
    assert grade(examples,result)['raw_grounded_rate']>=0.8
    assert not grade(examples,result)['passed']


def test_contrast_loss_rewards_token_supported_by_the_current_source():
    import torch
    from types import SimpleNamespace

    tokenizer=SimpleNamespace(encode=lambda text:SimpleNamespace(ids=[3,4]),token_to_id=lambda token:5)
    position=contrast_position({'labels':[-100,-100,3,2,5]},{'contrast_answer':'wrong'},tokenizer)
    assert position==(3,2,4)
    logits=torch.zeros((1,5,6),requires_grad=True)
    contrast_loss(logits,[position]).backward()
    assert logits.grad[0,3,2]<0 and logits.grad[0,3,4]>0
