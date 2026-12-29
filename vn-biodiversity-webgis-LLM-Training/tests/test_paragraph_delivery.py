import ast,json,shutil,stat,zipfile
from pathlib import Path,PurePosixPath
import pytest
from stac_bot.dataset import sha
from stac_bot.quality import SFTPolicy


def test_cells_parse_and_zip_validation_precedes_writes(tmp_path):
    script=Path(__file__).resolve().parents[1]/'kaggle/sft_cells.py'
    source=script.read_text(encoding='utf-8-sig')
    assert source.count('# %% Cell ')==3
    tree=ast.parse(source)
    functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='unpack_checked']
    scope={'Path':Path,'PurePosixPath':PurePosixPath,'zipfile':zipfile,'stat':stat,'shutil':shutil}
    exec(compile(ast.Module(body=functions,type_ignores=[]),str(script),'exec'),scope)
    archive=tmp_path/'bad.zip';dest=tmp_path/'dest';dest.mkdir()
    with zipfile.ZipFile(archive,'w') as z:z.writestr('ok.txt','first');z.writestr('../escape.txt','bad')
    with pytest.raises(ValueError,match='Unsafe'):scope['unpack_checked'](archive,dest)
    assert not list(dest.iterdir())
    with zipfile.ZipFile(archive,'w') as z:z.writestr('src\\stac_bot\\model.py','fixture')
    scope['unpack_checked'](archive,dest)
    assert (dest/'src/stac_bot/model.py').read_text()=='fixture'
    for cell in source.split('# %% Cell ')[1:]:ast.parse(cell.split('\n',1)[1])


@pytest.mark.parametrize('regresses',[False,True])
def test_runner_keeps_parent_when_new_generation_regresses_and_resumes_without_work(tmp_path,monkeypatch,regresses):
    from stac_bot import sft_run,train,evaluate
    root=tmp_path/'input';(root/'sft').mkdir(parents=True);parent=root/'parent.pt';parent.write_bytes(b'old model fixture')
    for name in ('train.jsonl','validation.jsonl','evaluation.jsonl'):(root/'sft'/name).write_text('fixture')
    (root/'tokenizer.json').write_text('fixture')
    files=[p for p in root.rglob('*') if p.is_file()]
    manifest={'kind':'stac-paragraph-sft-kaggle-v1','parent_sha256':sha(parent),
              'training_policy':SFTPolicy().to_dict(),'files_sha256':{p.relative_to(root).as_posix():sha(p) for p in files}}
    (root/'bundle.json').write_text(json.dumps(manifest))
    monkeypatch.setattr(train,'reviewed_sft_splits',lambda *a:([{},{}],[{},{}]))
    base_metrics={'paragraph_answer_token_f1':.2,'macro_answer_token_f1':.2,'exact_by_case':[True,False],
                  'invalid_or_missing_citations':0,'repeated':0,'answers_with_unsupported_numbers':0,
                  'paragraph_completion_rate':.5,'refusal_accuracy':None}
    def ev(file,tok,checkpoint,**kw):
        newer=Path(checkpoint).name=='best.pt'
        metrics={**base_metrics,'paragraph_answer_token_f1':.5 if newer else .2}
        if newer and regresses:metrics['answers_with_unsupported_numbers']=1
        predictions=[{'entity_id':str(i),'question':'q','reference':'r','source_urls':[],
                      'score':{'exact':i==0,'missing_citation':False}} for i in range(2)]
        return {'checkpoint_sha256':sha(checkpoint),'generation_budget':192,'evaluation_sha256':sha(file),
                'generation_metrics':metrics,'predictions':predictions,'invalid_citations':0,'repeated':0}
    def tuning(*args,**kw):
        out=Path(args[4]);out.mkdir(parents=True)
        (out/'best.pt').write_bytes(b'new model fixture');(out/'latest.pt').write_bytes(b'optimizer fixture')
        shutil.copy2(parent,out/'parent.pt')
        assert kw['baseline_evaluation']['checkpoint_sha256']==sha(parent)
        return {'selected':'candidate','steps':1,'early_stop':{'best_step':1},'policy':kw['policy'].to_dict()}
    monkeypatch.setattr(evaluate,'evaluate',ev);monkeypatch.setattr(train,'fine_tune',tuning)
    output=tmp_path/'result';selection=sft_run.run(root,parent,output)
    assert selection['selected']==('parent' if regresses else 'candidate')
    assert (output/'selected.pt').read_bytes()==(parent.read_bytes() if regresses else b'new model fixture')
    assert parent.read_bytes()==b'old model fixture'
    monkeypatch.setattr(evaluate,'evaluate',lambda *a,**kw:pytest.fail('Completed run must not evaluate again'))
    monkeypatch.setattr(train,'fine_tune',lambda *a,**kw:pytest.fail('Completed run must not train again'))
    assert sft_run.run(root,parent,output)==selection
