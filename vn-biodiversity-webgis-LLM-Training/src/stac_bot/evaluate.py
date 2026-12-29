"""Explicit greedy evaluation of a native checkpoint on reviewed evidence QA."""
import re
from .dataset import sha
from .train import rows,validate_sft,sft_prompt


def score(answer,row):
    normalize=lambda s:' '.join(s.casefold().split())
    expected=normalize(row['answer']);actual=normalize(answer)
    citations={int(x) for x in re.findall(r'\[(\d+)\]',answer)}
    allowed={e['number'] for e in row['evidence']}
    return {'exact':actual==expected,'invalid_citation':bool(citations-allowed),
            'missing_citation':not citations and not row.get('should_abstain',False),'repeated':bool(re.search(r'(.{8,}?)\1\1',actual))}


def evaluate(validation_file,tokenizer_path,checkpoint,*,device='cuda',budget=96):
    import math,torch
    from tokenizers import Tokenizer
    from .model import Config,Transformer
    from .train import encode_sft
    from .sft_training import generate_metrics
    from .quality import cases_signature
    if device=='cuda' and not torch.cuda.is_available():raise RuntimeError('CUDA unavailable; choose a GPU')
    if not 1<=budget<=512:raise ValueError('Invalid generation budget')
    tok=Tokenizer.from_file(str(tokenizer_path));state=torch.load(checkpoint,map_location='cpu',weights_only=True)
    if state.get('signature',{}).get('tokenizer')!=sha(tokenizer_path):raise ValueError('Checkpoint/tokenizer mismatch')
    if state['signature'].get('model_code')!=sha(__import__('pathlib').Path(__file__).with_name('model.py')):raise ValueError('Checkpoint model code changed')
    cfg=Config(**state['signature']['model']);model=Transformer(cfg).to(device);model.load_state_dict(state['model']);model.eval();del state
    examples=list(rows(validation_file))
    if not examples:raise ValueError('Evaluation data is empty')
    for row in examples:validate_sft(row)
    metrics,answers=generate_metrics(model,tok,examples,device,budget,return_answers=True)
    results=[{'entity_id':r['entity_id'],'question':r['question'],'kind':r.get('kind'),'answer':answer,
              'reference':r['answer'],'source_urls':[e['source_url'] for e in r['evidence']],
              'score':score(answer,r)} for answer,r in zip(answers,examples)]
    for case in metrics.get('grounded_cases',[]):
        index=case['index']
        results[index].update(grounded=case,evidence=examples[index]['evidence'])
    total=0.0;count=0;pad=tok.token_to_id('<pad>')
    encoded=[encode_sft(r,tok,cfg.context_length) for r in examples]
    with torch.inference_mode():
        for start in range(0,len(encoded),4):
            batch=encoded[start:start+4];length=max(len(r['input_ids']) for r in batch)
            x=torch.full((len(batch),length),pad,dtype=torch.long,device=device);y=torch.full_like(x,-100)
            for i,r in enumerate(batch):
                n=len(r['input_ids']);x[i,:n]=torch.tensor(r['input_ids'],device=device);y[i,:n]=torch.tensor(r['labels'],device=device)
            _,loss=model(x,y);n=int(y.ne(-100).sum());total+=float(loss)*n;count+=n
    mean=total/count
    if not math.isfinite(mean):raise ValueError('Non-finite evaluation loss')
    print(f'[Evaluation] {len(results)}/{len(results)}',flush=True)
    return {'checkpoint_sha256':sha(checkpoint),'tokenizer_sha256':sha(tokenizer_path),'evaluation_sha256':sha(validation_file),
            'cases_sha256':cases_signature(examples),'generation_budget':budget,'cases':len(results),'generation_metrics':metrics,
            'validation_loss':mean,'conditional_perplexity':math.exp(min(mean,700)),
            'exact':sum(r['score']['exact'] for r in results),'invalid_citations':sum(r['score']['invalid_citation'] for r in results),
            'missing_citations':sum(r['score']['missing_citation'] for r in results),'repeated':sum(r['score']['repeated'] for r in results),
            'predictions':results,'test_used':False,
            'limitations':['Generation proxies and loss do not establish semantic or ecological correctness.']}


def compare_results(baseline,candidate):
    """Never accept a newer checkpoint based on loss or aggregate gains alone."""
    if baseline['evaluation_sha256']!=candidate['evaluation_sha256']:
        raise ValueError('Evaluation data differs')
    a,b=baseline['predictions'],candidate['predictions']
    if len(a)!=len(b) or any((x['entity_id'],x['question'],x['reference'],x['source_urls'])!=(y['entity_id'],y['question'],y['reference'],y['source_urls']) for x,y in zip(a,b)):
        raise ValueError('Evaluation cases differ')
    lost=[i for i,(x,y) in enumerate(zip(a,b)) if x['score']['exact'] and not y['score']['exact']]
    gains=[i for i,(x,y) in enumerate(zip(a,b)) if not x['score']['exact'] and y['score']['exact']]
    passed=(bool(gains) and not lost and candidate['invalid_citations']<=baseline['invalid_citations'] and candidate['repeated']<=baseline['repeated'] and sum(r['score']['missing_citation'] for r in b)<=sum(r['score']['missing_citation'] for r in a))
    return {'candidate_passes_internal_gate':passed,'improved_cases':len(gains),'regressed_cases':len(lost),
            'baseline_checkpoint_sha256':baseline['checkpoint_sha256'],'candidate_checkpoint_sha256':candidate['checkpoint_sha256'],
            'evaluation_sha256':baseline['evaluation_sha256'],'regressed_indices':lost,'improved_indices':gains,
            'limitations':['Exact comparison is strict and may reject valid paraphrases','No external independent test or expert judgment is implied']}
