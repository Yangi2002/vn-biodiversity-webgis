"""Explicit Kaggle SFT runner with frozen validation and checkpoint preservation."""
import argparse,json,math
from pathlib import Path
from .dataset import sha

GROUNDED_BUNDLE = 'stac-grounded-assistant-kaggle-v1'
GROUNDED_RUN = 'stac-grounded-assistant-run-v1'
CATALOG_BUNDLE = 'stac-catalog-kaggle-v1'
CATALOG_RUN = 'stac-catalog-run-v1'
GROUNDING_BUNDLE = 'stac-grounding-80-kaggle-v1'
GROUNDING_RUN = 'stac-grounding-80-run-v1'


def check(bundle,parent):
    root=Path(bundle);m=json.loads((root/'bundle.json').read_text(encoding='utf-8'))
    if m.get('kind') not in {'stac-sft-kaggle-v1','stac-paragraph-sft-kaggle-v1','stac-paragraph-sft-kaggle-v2',
                            GROUNDED_BUNDLE,CATALOG_BUNDLE,GROUNDING_BUNDLE}:raise ValueError('Wrong SFT input')
    for name,digest in m['files_sha256'].items():
        target=(root/name).resolve()
        if not target.is_relative_to(root.resolve()) or sha(target)!=digest:raise ValueError('Bundle changed: '+name)
    if sha(parent)!=m['parent_sha256']:raise ValueError('Expected parent checkpoint differs from frozen bundle lineage')
    return root,m


def save(path,value):
    import os
    path=Path(path);tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(tmp,path)


def run(bundle,parent,output):
    from .train import fine_tune,reviewed_sft_splits
    from .evaluate import evaluate,compare_results
    root,m=check(bundle,parent);output=Path(output)
    from .quality import SFTPolicy,EarlyStop,compare_grounded
    from .sft_training import copy_atomic
    if m.get('kind') not in {'stac-paragraph-sft-kaggle-v1','stac-paragraph-sft-kaggle-v2',
                            GROUNDED_BUNDLE,CATALOG_BUNDLE,GROUNDING_BUNDLE} or not m.get('training_policy'):
        raise ValueError('Verified SFT recipe required')
    catalog=m['kind']==CATALOG_BUNDLE
    strict=m['kind']==GROUNDING_BUNDLE
    grounded=m['kind'] in {GROUNDED_BUNDLE,CATALOG_BUNDLE}
    policy=SFTPolicy(**m['training_policy'])
    train,validation=reviewed_sft_splits(root/'sft/train.jsonl',root/'sft/validation.jsonl')
    request={'kind':GROUNDING_RUN if strict else CATALOG_RUN if catalog else GROUNDED_RUN if grounded else ('stac-paragraph-sft-run-v2' if m['kind'].endswith('-v2') else 'stac-paragraph-sft-run-v1'),
             'bundle_sha256':sha(root/'bundle.json'),'parent_sha256':sha(parent),'runner_sha256':sha(__file__)}
    output.mkdir(parents=True,exist_ok=True)
    request_path=output/'request.json'
    if request_path.exists():
        if json.loads(request_path.read_text())!=request:raise ValueError('Output belongs to another run')
    else:save(request_path,request)
    if (output/'completion.json').exists():
        completed=json.loads((output/'completion.json').read_text())
        if completed.get('request')!=request:raise ValueError('Completion belongs to another frozen request')
        for name,digest in completed['files_sha256'].items():
            target=(output/name).resolve()
            if not target.is_relative_to(output.resolve()) or sha(target)!=digest:raise ValueError('Completed output changed: '+name)
        return json.loads((output/'selection.json').read_text())
    eval_file=root/'sft/evaluation.jsonl';tok=root/'tokenizer.json'
    baseline_file=output/'baseline.json'
    if baseline_file.exists():
        baseline=json.loads(baseline_file.read_text(encoding='utf-8'))
        if baseline['checkpoint_sha256']!=sha(parent) or baseline['evaluation_sha256']!=sha(eval_file) or baseline.get('generation_budget')!=policy.generation_budget:raise ValueError('Cached baseline mismatch')
    else:
        baseline=evaluate(eval_file,tok,parent,device='cuda',budget=policy.generation_budget);save(baseline_file,baseline)
    steps=math.ceil(len(train)/(4*policy.gradient_accumulation))*math.ceil(policy.max_epochs)
    model_out=output/'sft'
    # The first evaluation writes the first optimizer checkpoint. A fresh empty directory is safe.
    if (grounded or strict) and model_out.is_dir() and not (model_out/'latest.pt').exists():
        allowed={'parent.pt','best.pt','latest.pt.tmp','best.pt.tmp','parent.pt.tmp'}
        if any(path.name not in allowed for path in model_out.iterdir()):
            raise ValueError('Incomplete SFT state needs inspection')
        for name in ('parent.pt','best.pt'):
            if (model_out/name).is_file() and sha(model_out/name)!=sha(parent):
                raise ValueError('Unexpected checkpoint before first optimizer save')
        for path in model_out.iterdir():
            path.unlink()
        model_out.rmdir()
    summary=fine_tune(root/'sft/train.jsonl',root/'sft/validation.jsonl',tok,parent,model_out,
              steps=steps,batch_size=4,device='cuda',resume=(model_out/'latest.pt').is_file(),eval_every=policy.eval_every,policy=policy,baseline_evaluation=baseline)
    save(output/'training-summary.json',summary)
    candidate_path=model_out/('best.pt' if summary['selected']=='candidate' else 'latest.pt')
    candidate=evaluate(eval_file,tok,candidate_path,device='cuda',budget=policy.generation_budget)
    candidate['checkpoint_role']='best_eligible_candidate' if summary['selected']=='candidate' else 'last_attempt_rejected_by_training_gate'
    save(output/'candidate.json',candidate)
    comparison=compare_results(baseline,candidate)
    gate=EarlyStop(baseline['generation_metrics'],policy.patience,policy.min_delta).observe(candidate['generation_metrics'],summary['early_stop']['best_step'])
    comparison['generation_gate']=gate
    selected=summary['selected']=='candidate' and gate['improved'] and comparison['regressed_cases']==0
    extra_names=()
    reserved_key='catalog_promotion' if catalog else 'reserved_seven'
    if grounded:
        regression_file=root/'sft/postselection.jsonl'
        before=evaluate(regression_file,tok,parent,device='cuda',budget=policy.generation_budget)
        after=evaluate(regression_file,tok,candidate_path,device='cuda',budget=policy.generation_budget)
        holdout=compare_grounded(before['generation_metrics'],after['generation_metrics'])
        comparison['grounded_validation']=compare_grounded(baseline['generation_metrics'],candidate['generation_metrics'])
        comparison[reserved_key]=holdout
        prefix='promotion' if catalog else 'seven'
        extra_names=(prefix+'-before.json',prefix+'-after.json')
        save(output/extra_names[0],before)
        save(output/extra_names[1],after)
        selected=summary['selected']=='candidate' and gate['improved'] and holdout['safe'] and (
            catalog or bool(holdout['gained']))
    if strict:
        from .grounding_gate import grade
        from .train import rows
        validation_rows=list(rows(eval_file))
        summary80={'baseline_validation':grade(validation_rows,baseline),
                   'candidate_validation':grade(validation_rows,candidate),
                   'locked_test':None}
        selected=False
        if summary['selected']=='candidate' and summary80['candidate_validation']['passed']:
            final_file=root/'sft/final-evaluation.jsonl'
            final_path=output/'locked-test-candidate.json'
            if final_path.is_file():
                tested=json.loads(final_path.read_text(encoding='utf-8'))
                if tested['checkpoint_sha256']!=sha(candidate_path) or tested['evaluation_sha256']!=sha(final_file):
                    raise ValueError('A different candidate has already used the locked test')
            else:
                tested=evaluate(final_file,tok,candidate_path,device='cuda',budget=policy.generation_budget)
                tested['test_used']=True
                save(final_path,tested)
            summary80['locked_test']=grade(list(rows(final_file)),tested)
            selected=summary80['locked_test']['passed']
            extra_names=(final_path.name,)
        comparison['quality_target']=summary80
    save(output/'comparison.json',comparison)
    chosen=model_out/'best.pt' if selected else Path(parent)
    copy_atomic(chosen,output/'selected.pt')
    selection={'selected':'candidate' if selected else 'parent',
               'parent_sha256':m['parent_sha256'],'candidate_sha256':candidate['checkpoint_sha256'],
               'scope':'generation quality gate against frozen SFT parent; exact match diagnostic, not sole selection metric',
               'test_used':False,'train_examples':len(train),'validation_examples':len(validation),'optimizer_steps':summary['steps'],
               'policy':summary['policy'],'early_stop':summary['early_stop'],
               'selected_checkpoint':'selected.pt','selected_sha256':sha(output/'selected.pt')}
    if grounded:
        selection[reserved_key]=comparison[reserved_key]
        selection['scope']='validation checkpoint selection and a separate promotion set'
        selection['reserved_cases_used_for_optimizer_or_patience']=False
    if catalog:
        selection['final_test_used_for_selection']=False
        selection['test_used']=True
    if strict:
        selection['quality_target']=summary80
        selection['release_eligible']=selected
        selection['test_used']=summary80['locked_test'] is not None
        selection['scope']='raw native generation; locked test used once for release certification'
    save(output/'selection.json',selection)
    if catalog:
        result=evaluate(root/'sft/final-evaluation.jsonl',tok,output/'selected.pt',
                        device='cuda',budget=policy.generation_budget)
        result.update(test_used=True,used_for_selection=False)
        save(output/'final-selected.json',result)
        extra_names+=('final-selected.json',)
    names=('baseline.json','candidate.json','comparison.json','training-summary.json','selection.json','selected.pt','sft/latest.pt','sft/best.pt','sft/parent.pt')+extra_names
    save(output/'completion.json',{'request':request,'files_sha256':{name:sha(output/name) for name in names}})
    print(json.dumps({'selection':selection,'comparison':comparison},ensure_ascii=False,indent=2))
    return selection


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--bundle',required=True);p.add_argument('--parent',required=True)
    p.add_argument('--output',required=True);p.add_argument('--execute',action='store_true');a=p.parse_args()
    if not a.execute:p.error('--execute required')
    run(a.bundle,a.parent,a.output)


if __name__=='__main__':main()
