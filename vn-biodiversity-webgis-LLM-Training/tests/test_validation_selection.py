from stac_bot.train import select_validation


def test_validation_is_deterministic_balanced_and_ignores_input_order():
    records=[{'source_table':'animal','entity_id':str(i),'content':f'animal {i}'} for i in range(100)]
    records += [{'source_table':'plant','entity_id':str(i),'content':f'plant {i}'} for i in range(7)]
    records += [{'source_table':'park','entity_id':str(i),'content':f'park {i}'} for i in range(3)]
    first,summary=select_validation(records,limit=12)
    second,again=select_validation(reversed(records),limit=12)
    assert first==second and summary==again
    assert summary['selected']==12
    assert summary['selected_by_source']=={'animal':5,'park':3,'plant':4}
    assert summary['available_by_source']=={'animal':100,'park':3,'plant':7}


def test_validation_uses_every_record_when_below_limit():
    records=[{'source_table':'a','content':str(i)} for i in range(5)]
    selected,summary=select_validation(records)
    assert len(selected)==5 and summary['selected']==5


def test_continuation_requires_same_data_and_later_step():
    import pytest
    from stac_bot.train import validate_pretraining_parent
    sig={'dataset':'d','tokenizer':'t','model':{},'model_code':'m','batch_size':4,'eval_every':100,'device':'cuda','torch_version':'2','steps':2000}
    parent={'signature':{**sig,'steps':1000},'step':1000,'model':{},'optimizer':{},'rng':None,'torch_rng':None,'cuda_rng':[],'best':3}
    validate_pretraining_parent(parent,sig)
    with pytest.raises(ValueError,match='dataset'):
        validate_pretraining_parent(parent,{**sig,'dataset':'different'})
    with pytest.raises(ValueError,match='greater'):
        validate_pretraining_parent(parent,{**sig,'steps':1000})
