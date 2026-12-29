"""Fit a supervised source-choice adapter on a frozen native Transformer."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import os
import random

from .dataset import sha
from .paragraph_data import PARENT
from .sft_run import save
from .train import rows


def challenge_cases(records, *, limit_per_kind, seed, distractors=()):
    from .source_choice import document_slot, request_text

    pools=defaultdict(list)
    for row in records:
        pools[row['kind']].append(row)
    selected=[row for kind in sorted(pools) for row in pools[kind][:limit_per_kind]]
    evidence=[(row,doc,document_slot(doc)) for row in (*records,*distractors)
              for doc in row['evidence'] if document_slot(doc)]
    rng=random.Random(seed)
    cases=[]
    for row in selected:
        for positive in row['evidence']:
            if positive['document_id'] not in row['required_sources'] or not document_slot(positive):
                continue
            group,field,periods=document_slot(positive)
            if group=='environment':
                alt=[doc for other,doc,slot in evidence
                     if doc['content']!=positive['content'] and slot[0]==group and
                     (slot[1]!=field or {p[:2] for p in slot[2]}!={p[:2] for p in periods})]
            else:
                alt=[doc for other,doc,slot in evidence
                     if doc['content']!=positive['content'] and
                     (slot[0]==group and other['entity_id']!=row['entity_id']
                      or group=='species' and other['entity_id']==row['entity_id'] and slot[0]==group and slot[1]!=field)]
            unique={doc['content']:doc for doc in alt}
            candidates=list(unique.values())
            if not candidates:
                candidates=[doc for other,doc,slot in evidence if slot[0]!=group]
            if not candidates:
                continue
            negatives=rng.sample(candidates,min(2,len(candidates)))
            identity=next((doc for doc in row['evidence'] if doc.get('source_field')=='identity'),{})
            subject=(identity.get('identity_fields') or {}).get('common_name')
            if not subject and identity.get('content'):
                subject=identity['content'].split(' có tên khoa học là ',1)[0]
            options=[positive,*negatives]
            rng.shuffle(options)
            cases.append({'example_id':row['example_id'],'case_id':row.get('case_id',row['example_id']),
                          'kind':row['kind'],'slot':field,'target':options.index(positive),
                          'request':request_text(row['question'],positive,subject),'options':options})
    return cases


def evaluate_choices(model,features,cases):
    import torch

    correct_by_kind=Counter()
    counts=Counter()
    decisions=[]
    with torch.no_grad():
        for vec,case in zip(features,cases,strict=True):
            pick=int(model(vec).argmax())
            right=pick==case['target']
            counts[case['kind']]+=1
            correct_by_kind[case['kind']]+=right
            decisions.append({'case_id':case['case_id'],'slot':case['slot'],'correct':right,
                              'chosen':case['options'][pick]['content'],
                              'expected':case['options'][case['target']]['content']})
    return {'correct':sum(correct_by_kind.values()),'total':len(decisions),'per_kind':{
             kind:{'correct':correct_by_kind[kind],'total':counts[kind]} for kind in sorted(counts)},
            'decisions':decisions}


def eligible(baseline,candidate):
    return (candidate['correct']>baseline['correct'] and all(
        candidate['per_kind'][kind]['correct']>=result['correct']
        for kind,result in baseline['per_kind'].items()))


def run(parent,tokenizer,data,output,*,threads=4):
    import torch
    from torch.nn import functional as F
    from .grounded_answer import validate_draft
    from .inference import Generator
    from .source_choice import FEATURE_VERSION,SourceChoice,choice_features,scoped_reply

    parent_sha,tokenizer_sha=sha(parent),sha(tokenizer)
    dataset=json.loads((data/'manifest.json').read_text(encoding='utf-8'))
    if (parent_sha!=PARENT or dataset.get('intended_parent_checkpoint_sha256')!=PARENT or
            dataset['inputs']['tokenizer']!=tokenizer_sha or not dataset.get('training_ready')):
        raise ValueError('Unexpected parent, tokenizer or frozen SFT dataset')
    for name in ('train.jsonl','validation.jsonl','postselection.jsonl'):
        if sha(data/name)!=dataset['files_sha256'][name]:
            raise ValueError('Source data checksum differs: '+name)
    request={'kind':FEATURE_VERSION,'parent_sha256':parent_sha,'tokenizer_sha256':tokenizer_sha,
             'dataset_sha256':sha(data/'manifest.json'),'recipe_sha256':sha(__file__),
             'source_code_sha256':sha(Path(__file__).with_name('source_choice.py'))}
    if (output/'result.json').is_file():
        result=json.loads((output/'result.json').read_text(encoding='utf-8'))
        if result['request']!=request:
            raise ValueError('Output belongs to a different recipe')
        if result['selected']=='adapter' and sha(output/'source-selector.pt')!=result['selector_sha256']:
            raise ValueError('Selected adapter checksum differs')
        return result
    torch.set_num_threads(threads)
    torch.manual_seed(8401)
    partitions={name:list(rows(data/f'{name}.jsonl')) for name in ('train','validation','postselection')}
    cases={
        'train':challenge_cases(partitions['train'],limit_per_kind=12,seed=71),
        'validation':challenge_cases(partitions['validation'],limit_per_kind=8,seed=83),
        'reserved':challenge_cases(partitions['postselection'],limit_per_kind=7,seed=97,
                                   distractors=partitions['validation']),
    }
    if any(not part for part in cases.values()):
        raise ValueError('Incomplete source choice challenge')
    # Verify serving compilation of the held-out ground-truth documents before any optimizer step.
    frames=[]
    for row in partitions['postselection']:
        docs=[doc for doc in row['evidence'] if doc['document_id'] in row['required_sources']]
        result=scoped_reply(None,row['question'],docs,{})
        reason=validate_draft(result,required_sources=row['required_sources'])
        frames.append({'case_id':row['case_id'],'pass':reason is None,'reason':reason,'answer':result.get('answer','')})
    if not all(case['pass'] for case in frames):
        raise ValueError('Verified-source rendering failed its offline preflight')
    generator=Generator(parent,tokenizer,'cpu')
    features={}
    for name in ('train','validation'):
        features[name]=choice_features([(case['request'],case['options']) for case in cases[name]],
                                       generator.model,generator.tokenizer,generator.device)
        print(f'[{name}] {len(features[name])} source decisions',flush=True)
    selector=SourceChoice(generator.config.hidden_size)
    baseline=evaluate_choices(selector,features['validation'],cases['validation'])
    optimizer=torch.optim.AdamW(selector.parameters(),lr=0.015,weight_decay=0.01)
    validation_best=baseline
    best_state=None
    wait=0
    history=[]
    indices=list(range(len(cases['train'])))
    for epoch in range(1,17):
        random.Random(8401+epoch).shuffle(indices)
        losses=[]
        for start in range(0,len(indices),16):
            batch=indices[start:start+16]
            optimizer.zero_grad(set_to_none=True)
            loss=torch.stack([F.cross_entropy(selector(features['train'][index]).unsqueeze(0),
                             torch.tensor([cases['train'][index]['target']])) for index in batch]).mean()
            loss.backward()
            optimizer.step()
            losses.append(float(loss.detach()))
        report=evaluate_choices(selector,features['validation'],cases['validation'])
        if eligible(baseline,report) and report['correct']>validation_best['correct']:
            best_state={key:value.detach().clone() for key,value in selector.state_dict().items()}
            validation_best=report
            wait=0
        else:
            wait+=1
        history.append({'epoch':epoch,'loss':sum(losses)/len(losses),'correct':report['correct'],
                        'total':report['total'],'selected_so_far':best_state is not None})
        print(json.dumps(history[-1]),flush=True)
        if wait>=4:
            break
    features['reserved']=choice_features([(case['request'],case['options']) for case in cases['reserved']],
                                         generator.model,generator.tokenizer,generator.device)
    before=evaluate_choices(SourceChoice(generator.config.hidden_size),features['reserved'],cases['reserved'])
    if best_state:
        selector.load_state_dict(best_state)
    after=evaluate_choices(selector,features['reserved'],cases['reserved'])
    accepted=best_state is not None and after['correct']>=before['correct'] and all(
        after['per_kind'][kind]['correct']>=scores['correct'] for kind,scores in before['per_kind'].items())
    output.mkdir(parents=True,exist_ok=True)
    artifact=output/'source-selector.pt'
    result={'request':request,'selected':'adapter' if accepted else 'parent_only',
            'optimizer_steps':len(history)*((len(indices)+15)//16),'history':history,
            'frozen_native_weights':True,'train_choices':len(indices),'validation_before':baseline,
            'validation_after':validation_best,'reserved_before':before,'reserved_after':after,
            'verified_source_rendering':frames,'reserved_used_for_optimizer':False}
    if accepted:
        temporary=artifact.with_suffix('.tmp')
        torch.save({'kind':FEATURE_VERSION,'validated':True,'parent_sha256':parent_sha,
                    'tokenizer_sha256':tokenizer_sha,'state':selector.state_dict()},temporary)
        os.replace(temporary,artifact)
        result['selector_sha256']=sha(artifact)
    save(output/'result.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent',type=Path,default=Path('artifacts/releases/stac-native-sft-v1-local/model.pt'))
    parser.add_argument('--tokenizer',type=Path,default=Path('artifacts/tokenizers/stac-tokenizer-v1.json'))
    parser.add_argument('--dataset',type=Path,default=Path('datasets/stac-grounded-sft-v1'))
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--threads',type=int,default=4)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:
        parser.error('--execute required to fit and save the adapter')
    report=run(args.parent,args.tokenizer,args.dataset,args.output,threads=args.threads)
    print(json.dumps({key:report[key] for key in ('selected','optimizer_steps','train_choices')},ensure_ascii=False))


if __name__=='__main__':
    main()
