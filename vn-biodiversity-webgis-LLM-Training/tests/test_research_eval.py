import copy,json,zipfile
from pathlib import Path
from types import SimpleNamespace
from tokenizers import Tokenizer,models,pre_tokenizers
from stac_bot import research_eval as r
from stac_bot.dataset import sha


def example(entity='species:a',kind='redlist'):
    return {'entity_id':entity,'example_id':entity,'kind':kind,'question':'Alpha one được phân hạng gì?',
            'answer':'Phân hạng: VU. [1]','evidence':[{'number':1,'content':'Alpha one: VU.','source_url':'https://example.org/1','source_entity_id':entity}],
            'approved':True,'human_reviewed':True,'reviewer':'fixture','should_abstain':False}


def test_support_does_not_credit_wrong_species_or_wrong_gee_variable():
    e=example()['evidence']
    assert r.support(e,[{'content':e[0]['content'],'entity_id':'species:b'}])==[None]
    assert r.support(e,[{'content':e[0]['content'],'entity_id':'species:a'}])==[1]
    gold=[{'source_table':'gee_environmental_values','run_id':'r','evidence_id':'e','variable':'ndvi','region_key':'vn'}]
    doc={**gold[0],'variable':'rain'}
    assert r.support(gold,[doc])==[None]


def test_counterfactual_changes_only_explicit_values_and_is_marked_synthetic():
    row=example();before=copy.deepcopy(row);v=dict(r.variants(row))
    assert row==before
    assert v['changed_category']['synthetic'] is True
    assert 'EN' in v['changed_category']['answer'] and 'EN' in v['changed_category']['evidence'][0]['content']
    assert v['no_evidence']['answer']=='Không đủ bằng chứng để trả lời.'
    number=example(kind='gee_value');number.update(answer='ndvi: 0.25 1; trạng thái available. [1]')
    number['evidence'][0]['content']='Vùng VN; ndvi: 0.25 1; kỳ 2024-01-01.'
    changed=dict(r.variants(number))['changed_value']
    assert '7.50' in changed['answer'] and '2024-01-01' in changed['evidence'][0]['content']


def test_preparation_resume_and_package_do_not_run_model_or_train(tmp_path,monkeypatch):
    monkeypatch.setattr(r,'preflight_database',lambda:None)
    source=tmp_path/'source';source.mkdir();out=tmp_path/'eval'
    tok=Tokenizer(models.WordLevel({'<pad>':0,'<unk>':1,'<eos>':2},unk_token='<unk>'));tok.pre_tokenizer=pre_tokenizers.Whitespace()
    token=tmp_path/'tokenizer.json';tok.save(str(token))
    for part in ('train','validation','test'):
        row=example('species:'+part)
        (source/(part+'.jsonl')).write_text(json.dumps(row)+'\n',encoding='utf-8')
    m={'kind':'stac-reviewed-sft-v1','inputs':{'tokenizer':sha(token)},'files_sha256':{p+'.jsonl':sha(source/(p+'.jsonl')) for p in ('train','validation','test')}}
    (source/'manifest.json').write_text(json.dumps(m))
    calls=[]
    def fake(row,*args):
        calls.append(row['entity_id']);d={**row['evidence'][0],'document_id':'d','entity_id':row['entity_id']}
        return {'status':'evidence_ready','documents':[d],'keyword_documents':[d]}
    monkeypatch.setattr(r,'capture',fake)
    result=r.prepare(source,token,out)
    assert result['cases']==6 and len(calls)==2
    suite=list(r.rows(out/'suite.jsonl'))
    assert not any(x['synthetic'] for x in suite if x['partition']=='test')
    assert len([x for x in suite if x['partition']=='test'])==2
    assert r.prepare(source,token,out,resume=True)['status']=='prepared_snapshot_verified'
    assert len(calls)==2
    archive=tmp_path/'evaluation-fixture.zip';r.package(out,token,archive)
    with zipfile.ZipFile(archive) as z:
        assert 'src/stac_bot/research_eval.py' in z.namelist()
        assert not any('\\' in name for name in z.namelist())
    original_hash=sha(out/'suite.jsonl')
    def no_live_capture(*args,**kwargs):raise AssertionError('Replay must not query the database')
    monkeypatch.setattr(r,'capture',no_live_capture);monkeypatch.setattr(r,'preflight_database',no_live_capture)
    replayed=r.prepare(source,token,tmp_path/'repacked',capture_source=out)
    assert replayed['cases']==6 and sha(out/'suite.jsonl')==original_hash


def test_context_packing_keeps_whole_sources():
    tok=SimpleNamespace(encode=lambda text:SimpleNamespace(ids=text.split()))
    selected,omitted=r.packed('Question',[{'content':'word '*100,'document_id':'long'}],tok,context=20,budget=5)
    assert selected==[] and omitted==['long']


def test_numeric_diagnostic_ignores_citations_and_normalizes_decimals():
    result=r.source_diagnostics('0.50 mm, 99 m. [1]',[{'content':'0.5 mm. [1]'}])
    assert result['numeric_tokens_not_in_sources']==['99']


def test_final_comparison_does_not_select_on_test(tmp_path):
    request={'suite':'s','tokenizer':'t','scope':'all','budget':96,'code':'c','torch':'v'}
    for name in ('baseline','candidate'):
        r.save(tmp_path/(name+'-request.json'),request)
        r.save(tmp_path/(name+'-summary.json'),{})
        items=[]
        for mode in ('oracle','changed_category'):
            items.append({'case_id':'pair:'+mode,'partition':'validation','mode':mode,'kind':'redlist',
                          'reference_scorable':True,'score':{'exact':name=='candidate'}})
        with (tmp_path/(name+'-answers.jsonl')).open('w') as f:
            for item in items:f.write(json.dumps(item)+'\n')
    result=r.compare_evaluations(tmp_path)
    assert result['checkpoint_selection_performed'] is False
    assert result['source_change_pairs']['candidate']['changed_category:both_exact']==1


def test_postgres_metadata_serializes_without_losing_decimal_precision(tmp_path):
    from datetime import date,datetime,timezone
    from decimal import Decimal
    from uuid import UUID
    path=tmp_path/'capture.json'
    data={'documents':[{'observed_date':date(2024,1,2),'time':datetime(2024,1,2,3,4,tzinfo=timezone.utc),
                       'value':Decimal('0.123456789012345678901'),'id':UUID('12345678-1234-5678-1234-567812345678')}]}
    r.save(path,data);loaded=json.loads(path.read_text(encoding='utf-8'))['documents'][0]
    assert loaded['observed_date']=='2024-01-02'
    assert loaded['time']=='2024-01-02T03:04:00+00:00'
    assert loaded['value']=='0.123456789012345678901'
    assert loaded['id']=='12345678-1234-5678-1234-567812345678'
    before=path.read_bytes()
    import pytest
    with pytest.raises(TypeError):r.save(path,{'unsupported':object()})
    assert path.read_bytes()==before


def test_only_known_serialization_fix_can_resume_old_capture(tmp_path):
    old='33ff4d2e75e9ddb20c6f1d7147dd4097f06022bb82e4930acc1f0f9641d65d91'
    previous={'code':old,'retrieval_code':{'research_eval.py':old,'rag.py':'unchanged'},'tokenizer':'t'}
    current={'code':'fixed','retrieval_code':{'research_eval.py':'fixed','rag.py':'unchanged'},'tokenizer':'t'}
    r.save(tmp_path/'captures'/'one.json',{'status':'ok','documents':[]})
    original=(tmp_path/'captures/one.json').read_bytes()
    wrong=copy.deepcopy(current);wrong['tokenizer']='other'
    assert not r.upgrade_serialization_request(tmp_path,previous,wrong)
    assert r.upgrade_serialization_request(tmp_path,previous,current)
    assert (tmp_path/'captures/one.json').read_bytes()==original
    assert json.loads((tmp_path/'request-before-json-fix.json').read_text())==previous
    r.save(tmp_path/'manifest.json',{'completed':True})
    assert not r.upgrade_serialization_request(tmp_path,previous,current)
