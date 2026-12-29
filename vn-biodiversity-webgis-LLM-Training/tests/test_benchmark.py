import json
import pytest
from stac_bot.benchmark import evaluate_retrieval


def test_benchmark_requires_review_and_calculates_reciprocal_rank(tmp_path):
    path=tmp_path/'eval.jsonl'
    case={'question':'q','human_reviewed':True,'reviewer':'r','expected_document_ids':['b']}
    path.write_text(json.dumps(case)+'\n',encoding='utf-8')
    result=evaluate_retrieval(path,lambda q,limit:{'evidence':[{'document_id':'a'},{'document_id':'b'}]})
    assert result['hit_at_k']==1 and result['mrr_at_k']==0.5
    case['human_reviewed']=False;path.write_text(json.dumps(case),encoding='utf-8')
    with pytest.raises(ValueError):evaluate_retrieval(path,lambda q,limit:{'evidence':[]})
