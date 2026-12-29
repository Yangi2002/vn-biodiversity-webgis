import copy
import pytest
from stac_bot.train import validate_sft,reviewed_sft_splits,encode_sft
from stac_bot.evaluate import score,compare_results


def example():
    return {'approved':True,'human_reviewed':True,'reviewer':'reviewer','entity_id':'species:1',
            'question':'Loài sống ở đâu?','answer':'Trong rừng. [1]',
            'evidence':[{'number':1,'content':'Trong rừng.','source_url':'https://example.org/1'}]}


def test_sft_requires_review_and_valid_citation():
    r=example();assert validate_sft(r)
    r['human_reviewed']=False
    with pytest.raises(ValueError):validate_sft(r)
    r=example();r['answer']='Trong rừng. [2]'
    with pytest.raises(ValueError):validate_sft(r)


def test_same_entity_or_evidence_cannot_cross_splits(tmp_path):
    import json
    a=example();b=copy.deepcopy(a);p=tmp_path/'a';q=tmp_path/'b'
    p.write_text(json.dumps(a),encoding='utf-8');q.write_text(json.dumps(b),encoding='utf-8')
    with pytest.raises(ValueError,match='entity leakage'):reviewed_sft_splits(p,q)
    b['entity_id']='species:2';q.write_text(json.dumps(b),encoding='utf-8')
    with pytest.raises(ValueError,match='evidence leakage'):reviewed_sft_splits(p,q)


def test_exact_score_flags_unsupported_citation():
    r=example();assert score(r['answer'],r)['exact']
    assert score('Trong rừng. [2]',r)['invalid_citation']


def test_reviewed_absence_uses_only_explicit_refusal():
    r=example();r.update(should_abstain=True,evidence=[],answer='Không đủ bằng chứng để trả lời.')
    assert validate_sft(r)
    r['answer']='Có ở đây.'
    with pytest.raises(ValueError):validate_sft(r)


def test_answer_targets_shift_once_and_include_eos():
    from types import SimpleNamespace
    class CharacterTokenizer:
        def token_to_id(self,token):return 2
        def encode(self,text):return SimpleNamespace(ids=[ord(c)+10 for c in text])
    r=example();t=CharacterTokenizer();from stac_bot.train import sft_prompt
    prefix=t.encode(sft_prompt(r)).ids;answer=t.encode(' '+r['answer']).ids+[2]
    result=encode_sft(r,t,4096)
    assert result['input_ids']==(prefix+answer)[:-1]
    assert result['labels']==([-100]*len(prefix)+answer)[1:]
    with pytest.raises(ValueError,match='exceeds'):encode_sft(r,t,16)


def test_compare_rejects_a_candidate_that_loses_old_successes():
    def pred(entity,correct):
        return {'entity_id':entity,'question':'q','reference':'r','source_urls':['s'],'score':{'exact':correct,'missing_citation':False}}
    base={'evaluation_sha256':'x','checkpoint_sha256':'a','invalid_citations':0,'repeated':0,
          'predictions':[pred('1',True),pred('2',False),pred('3',False)]}
    new={'evaluation_sha256':'x','checkpoint_sha256':'b','invalid_citations':0,'repeated':0,
         'predictions':[pred('1',False),pred('2',True),pred('3',True)]}
    assert not compare_results(base,new)['candidate_passes_internal_gate']
    new['predictions'][0]['score']['exact']=True
    assert compare_results(base,new)['candidate_passes_internal_gate']
    new['predictions'][1]['score']['missing_citation']=True
    assert not compare_results(base,new)['candidate_passes_internal_gate']
