import pytest
from stac_bot.rag import reciprocal_rank,search,environment


def test_hybrid_retrieval_rewards_agreement_and_deduplicates():
    a={'document_id':'a'};b={'document_id':'b'};c={'document_id':'c'}
    result=reciprocal_rank([[a,b,b],[b,c]])
    assert [r['document_id'] for r in result]==['b','a','c']


def test_invalid_inputs_fail_before_any_db_call():
    with pytest.raises(ValueError):search('test',vector=[float('nan')],embedding_model='x')
    with pytest.raises(ValueError):search('test',vector=[1.0])
    with pytest.raises(ValueError):environment('region','2024-02-01','2024-01-01')
