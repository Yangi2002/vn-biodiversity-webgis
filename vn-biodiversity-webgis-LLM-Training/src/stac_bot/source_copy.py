"""Experimental copy decoder on frozen native states. It does not replace raw SFT evaluation."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random
import re

import torch
from torch import nn
from torch.nn import functional as F

from .decode import step
from .evidence_facts import fact_pattern, source_fact


@dataclass(frozen=True)
class CopyInput:
    question: str
    sources: tuple[tuple[str,str], ...]


@dataclass(frozen=True)
class CopyCase:
    request: CopyInput
    source_index: int
    expected: str
    axis: str
    pair: str
    source_ids: tuple[str,...]


def _case_id(*items):
    return hashlib.sha256('\0'.join(items).encode()).hexdigest()


def _pairs(rows):
    groups=defaultdict(list)
    for row in rows:
        if row.get('pair_id'):
            groups[row['pair_id']].append(row)
    return [tuple(pair) for _,pair in sorted(groups.items()) if len(pair)==2
            and pair[0]['quality_axis']==pair[1]['quality_axis']]


def make_cases(rows, *, per_axis, seed, excluded_rows=(), excluded_facts=()):
    """Make seen/unseen tests with same-field distractors and randomized source order."""
    excluded=set(excluded_rows)
    locked_facts=set(excluded_facts)
    available=[]
    for pair in _pairs(rows):
        facts=tuple(source_fact(r) for r in pair)
        if any(r['example_id'] in excluded or (r['quality_axis'],f.casefold()) in locked_facts
               for r,f in zip(pair,facts,strict=True)):
            continue
        available.append(pair)
    rng=random.Random(seed)
    rng.shuffle(available)
    pools=defaultdict(list)
    for pair in available:
        for row in pair:
            pools[row['quality_axis']].append(row)
    count=Counter()
    result=[]
    for pair in available:
        a,b=pair
        axis=a['quality_axis']
        if count[axis]>=per_axis:
            continue
        values={source_fact(a),source_fact(b)}
        same_var=a['evidence'][0].get('variable_key')
        reserved={r['evidence'][0]['document_id'] for r in pair}
        choices=[r for r in pools[axis] if r['evidence'][0]['document_id'] not in reserved
                 and r['evidence'][0].get('variable_key')==same_var and source_fact(r) not in values]
        unique={r['evidence'][0]['content']:r for r in choices}
        if not unique:
            continue
        decoys=rng.sample(list(unique.values()), min(2,len(unique)))
        markers=rng.sample(range(100,999), len(decoys)+1)
        handles=[f'H{n}' for n in markers]
        expected_handle=handles[0]
        question=f'Chỉ dùng hồ sơ {expected_handle}. {a["question"]}'
        pair_key=_case_id(str(seed),a['pair_id'],str(count[axis]))
        order=list(range(len(handles)))
        rng.shuffle(order)
        stable=[tuple(order),tuple(reversed(order))]
        for row,permutation in zip(pair,stable,strict=True):
            docs=[row['evidence'][0],*(d['evidence'][0] for d in decoys)]
            request=CopyInput(question,tuple((handles[i],docs[i]['content']) for i in permutation))
            result.append(CopyCase(request,permutation.index(0),source_fact(row),axis,pair_key,
                                   tuple(docs[i]['document_id'] for i in permutation)))
        count[axis]+=1
    return result


def encode_input(request, tokenizer, context_limit):
    """Return prompt tokens and source token boundaries without accepting answer labels."""
    prompt=f'Câu hỏi: {request.question}\n'
    docs=[]
    request_tags=set(re.findall(r'\bH\d{3}\b',request.question))
    for handle,source in request.sources:
        prompt+=f'{handle}: '
        start=len(prompt)
        prompt+=source+'\n'
        docs.append((start,len(prompt)-1,handle,source))
    encoding=tokenizer.encode(prompt)
    if len(encoding.ids)>context_limit:
        raise ValueError('Copy probe input exceeds native context')
    positions, refs, offsets, lexical=[],[],[],[]
    for index,(left,right) in enumerate(encoding.offsets):
        for doc_index,(start,stop,handle,source) in enumerate(docs):
            if right<=start or left>=stop:
                continue
            a,b=max(start,left)-start,min(stop,right)-start
            if a>=b or not source[a:b].strip():
                break
            positions.append(index)
            refs.append(doc_index)
            offsets.append((a,b))
            token=source[a:b]
            lexical.append((float(handle in request_tags),float(bool(re.search(r'\d',token))),
                            float(bool(re.search(r'[^\W\d_]',token))),
                            float(token[:1].isspace()), float(token[-1:].isspace())))
            break
    if not positions:
        raise ValueError('No visible source tokens')
    return encoding.ids,positions,refs,offsets,lexical


def case_target(case, refs, offsets):
    text=case.request.sources[case.source_index][1]
    for match in fact_pattern(case.expected).finditer(text):
        start,end=match.span()
        aligned=[i for i,(ref,(a,b)) in enumerate(zip(refs,offsets,strict=True))
                 if ref==case.source_index and a<end and b>start]
        if aligned and text[offsets[aligned[0]][0]:offsets[aligned[-1]][1]].strip()==case.expected:
            return aligned[0],aligned[-1]
    raise ValueError('Expected source span cannot be decoded on token boundaries')


def typed_spans(request, refs, offsets):
    """List whole values from visible text, without selecting the correct value or source."""
    question=request.question.casefold()
    if 'mã taxon' in question:
        patterns=[re.compile(r'(?<![\w.,+\-])[1-9]\d*(?!\w|[.,]\d)')]
    elif 'tên khoa học' in question:
        genus=r'(?<!\w)[A-Z][a-z]+'
        epithet=r'[a-z][a-z-]+'
        patterns=[re.compile(genus+r'\s+'+r'\s+'.join([epithet]*n)+r'(?![\w-])') for n in (1,2)]
        patterns.append(re.compile(genus+r'\s+(?:sp|spp)\.'))
    else:
        patterns=[re.compile(r'(?<![\w.,+\-])[+\-]?\d+(?:[,.]\d+)?(?:[eE][+\-]?\d+)?(?![\w-]|[.,]\d)')]

    candidates=set()
    for ref,(_,text) in enumerate(request.sources):
        positions=[(i,a,b) for i,(source,(a,b)) in enumerate(zip(refs,offsets,strict=True)) if source==ref]
        for pattern in patterns:
            for hit in pattern.finditer(text):
                lo,hi=hit.span()
                overlap=[(i,a,b) for i,a,b in positions if a<hi and b>lo]
                if overlap and text[overlap[0][1]:overlap[-1][2]].strip()==hit[0]:
                    candidates.add((overlap[0][0],overlap[-1][0]))
    return sorted(candidates)


def encode_cases(model, tokenizer, cases, *, supervised=False):
    """Cache native states using only the visible question and source texts."""
    prepared=[]
    skipped=Counter()
    for case in cases:
        ids,positions,refs,offsets,lexical=encode_input(case.request,tokenizer,model.config.context_length)
        target=None
        if supervised:
            try:
                target=case_target(case,refs,offsets)
            except ValueError:
                skipped[case.axis]+=1
                continue
        prepared.append((case,ids,positions,refs,offsets,lexical,target))
    counts=Counter(r[0].pair for r in prepared)
    for row in prepared:
        if counts[row[0].pair]!=2:
            skipped[row[0].axis]+=1
    prepared=[r for r in prepared if counts[r[0].pair]==2]
    examples=[]
    pad=tokenizer.token_to_id('<pad>')
    device=next(model.parameters()).device
    with torch.no_grad():
        for start in range(0,len(prepared),8):
            batch=prepared[start:start+8]
            width=max(len(r[1]) for r in batch)
            ids=torch.full((len(batch),width),pad,dtype=torch.long,device=device)
            for i,r in enumerate(batch):
                ids[i,:len(r[1])]=torch.as_tensor(r[1],device=device)
            positions=torch.arange(width,device=device).expand_as(ids)
            mask=positions<torch.as_tensor([len(r[1]) for r in batch],device=device)[:,None]
            hidden,_=step(model,ids,positions,mask)
            for i,(case,_,source_positions,refs,offsets,lexical,target) in enumerate(batch):
                native=hidden[i,source_positions].to('cpu')
                hints=torch.tensor(lexical,dtype=native.dtype)
                examples.append((case,torch.cat([native,hints],dim=1),refs,offsets,target))
    return examples,dict(skipped)


class EvidencePointer(nn.Module):
    """Learn start/end actions over source tokens, with no vocabulary head or answer lookup."""

    def __init__(self, hidden_size):
        super().__init__()
        self.hidden_size=hidden_size
        self.net=nn.Sequential(nn.Linear(hidden_size+5,96),nn.GELU(),nn.Linear(96,2))

    def forward(self, features):
        hidden=F.layer_norm(features[...,:self.hidden_size], (self.hidden_size,))
        return self.net(torch.cat((hidden,features[...,self.hidden_size:]),dim=-1))


def decode_span(logits, refs, *, maximum_tokens=24):
    """Select a contiguous span from one source, using only the learned scores."""
    n=len(refs)
    positions=torch.arange(n,device=logits.device)
    references=torch.as_tensor(refs,device=logits.device)
    distance=positions[None,:]-positions[:,None]
    legal=(references[:,None]==references[None,:]) & (distance>=0) & (distance<maximum_tokens)
    score=logits[:,0,None]+logits[None,:,1]
    index=int(score.masked_fill(~legal,-torch.inf).argmax())
    return index//n,index%n


def fit_pointer(examples, hidden_size, *, typed=False, epochs=14, seed=417):
    torch.manual_seed(seed)
    head=EvidencePointer(hidden_size)
    optim=torch.optim.AdamW(head.parameters(),lr=0.003)
    indices=list(range(len(examples)))
    for epoch in range(epochs):
        rng=random.Random(seed+epoch)
        rng.shuffle(indices)
        for start in range(0,len(indices),16):
            batch=[examples[i] for i in indices[start:start+16]]
            max_tokens=max(len(ex[1]) for ex in batch)
            x=torch.zeros((len(batch),max_tokens,hidden_size+5))
            mask=torch.zeros((len(batch),max_tokens),dtype=torch.bool)
            for i,(_,features,_,_,_) in enumerate(batch):
                x[i,:len(features)]=features
                mask[i,:len(features)]=True
            logits=head(x).masked_fill(~mask[...,None],-torch.inf)
            bounds=torch.tensor([row[-1] for row in batch])
            if typed:
                objectives=[]
                for i,(case,_,refs,offsets,target) in enumerate(batch):
                    options=typed_spans(case.request,refs,offsets)
                    if target not in options:
                        continue
                    a,b=zip(*options,strict=True)
                    scores=logits[i,list(a),0]+logits[i,list(b),1]
                    objectives.append(F.cross_entropy(scores[None,:],torch.tensor([options.index(target)])))
                if not objectives:
                    continue
                loss=torch.stack(objectives).mean()
            else:
                loss=F.cross_entropy(logits[:,:,0],bounds[:,0])+F.cross_entropy(logits[:,:,1],bounds[:,1])
            optim.zero_grad(set_to_none=True)
            loss.backward()
            optim.step()
    return head.eval()


def read_span(head, request, features, refs, offsets, *, typed):
    with torch.no_grad():
        logits=head(features)
        if typed:
            options=typed_spans(request,refs,offsets)
            if not options:
                return None,''
            a,b=zip(*options,strict=True)
            choice=int((logits[list(a),0]+logits[list(b),1]).argmax())
            lo,hi=options[choice]
        else:
            lo,hi=decode_span(logits,refs)
    chosen=refs[lo]
    start,end=offsets[lo][0],offsets[hi][1]
    return chosen, request.sources[chosen][1][start:end].strip()


def evaluate_pointer(head, examples, *, typed=False):
    counts,correct=Counter(),Counter()
    sources=Counter()
    grouped=defaultdict(list)
    details=[]
    with torch.no_grad():
        for case,features,refs,offsets,_ in examples:
            chosen,value=read_span(head,case.request,features,refs,offsets,typed=typed)
            passed=chosen==case.source_index and value==case.expected
            counts[case.axis]+=1
            correct[case.axis]+=passed
            sources[case.axis]+=chosen==case.source_index
            grouped[case.pair].append((passed,value))
            details.append({'pair':case.pair,'axis':case.axis,'expected':case.expected,'copied':value,
                            'expected_source':case.source_ids[case.source_index],
                            'chosen_source':case.source_ids[chosen] if chosen is not None else None,'passed':passed})
    pair_pass=sum(len(pair)==2 and all(p[0] for p in pair) and pair[0][1]!=pair[1][1]
                  for pair in grouped.values())
    return {'by_axis':{axis:{'passed':correct[axis],'cases':count,'source_correct':sources[axis]}
                       for axis,count in sorted(counts.items())},
            'correct':sum(correct.values()),'cases':sum(counts.values()),'correct_pairs':pair_pass,
            'pairs':len(grouped),'predictions':details}


def fresh_external_rows(tokenizer, blocked_sources, blocked_facts):
    """Read unused verified GBIF records without using the frozen final-test partition."""
    import psycopg

    from .data import settings
    from .grounding_data import external_rows, identity_pairs, sql_evidence
    from .sft_data import verify
    from .train import rows

    catalog_path=Path('datasets/stac-catalog-sft-v1')
    verify(catalog_path)
    catalog={r['entity_id']:r for r in rows(catalog_path/'catalog-labels.jsonl')
             if r['nominal_partition']!='test'}
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        external=sql_evidence(conn,schema,catalog)
    unused=[r for r in external_rows(catalog,external,tokenizer)
            if r['evidence'][0].get('provider')=='GBIF'
            and r['evidence'][0]['document_id'] not in blocked_sources
            and ('external',source_fact(r,'external')) not in blocked_facts]
    return list(identity_pairs(unused,tokenizer,'external','verified_external',
                               'Nguồn GBIF đang xem ghi mã taxon nào cho loài trong hồ sơ?'))


def run(dataset, checkpoint, tokenizer_path, *, typed=False, generate=False,
        constrained=False, exclude_report=None):
    from .dataset import sha
    from .grounding_gate import TARGET
    from .inference import Generator
    from .paragraph_data import PARENT
    from .sft_data import verify
    from .train import rows

    binding=verify(dataset)
    if sha(checkpoint)!=PARENT or sha(tokenizer_path)!=binding['inputs']['tokenizer']:
        raise ValueError('The retained checkpoint and dataset tokenizer are required')
    train_rows=list(rows(dataset/'train.jsonl'))
    validation=list(rows(dataset/'validation.jsonl'))
    # The original raw-generation validation and untouched promotion test remain frozen.
    original_validation=list(rows(dataset/'evaluation.jsonl'))
    prior_probe_pairs=set()
    for axis in ('environment','profile','external'):
        prior=next((row for row in original_validation if row.get('pair_id') and row.get('quality_axis')==axis),None)
        if prior:
            prior_probe_pairs.add(prior['pair_id'])
    old_probe_rows={row['example_id'] for row in original_validation if row.get('pair_id') in prior_probe_pairs}
    training=make_cases(train_rows,per_axis=60,seed=11)
    provided={key for item in training for key in item.source_ids}
    known={(r['quality_axis'],source_fact(r).casefold()) for r in train_rows if r.get('pair_id')
           and r['evidence'][0]['document_id'] in provided}
    held_rows=[r for r in validation if not any(d['document_id'] in provided for d in r['evidence'])]
    held=make_cases(held_rows,per_axis=12,seed=827,excluded_rows=old_probe_rows,excluded_facts=known)
    previous_sources=set()
    if typed:
        from tokenizers import Tokenizer
        previous_sources={key for case in held for key in case.source_ids}
        previously_examined={(case.axis,case.expected.casefold()) for case in held}
        if exclude_report:
            earlier=json.loads(exclude_report.read_text(encoding='utf-8'))
            if earlier['checkpoint_sha256']!=PARENT:
                raise ValueError('Exclusion report must use the same pinned checkpoint')
            for row in earlier['candidate']['predictions']:
                previous_sources.add(row['expected_source'])
                previously_examined.add((row['axis'],row['expected'].casefold()))
        extra=fresh_external_rows(Tokenizer.from_file(str(tokenizer_path)),
                                  provided | previous_sources,known | previously_examined)
        eligible=[r for r in [*held_rows,*extra]
                  if not any(d['document_id'] in previous_sources for d in r['evidence'])]
        held=make_cases(eligible,per_axis=12,seed=2841,
                        excluded_rows=old_probe_rows,excluded_facts=known | previously_examined)
    print(f'[Copy probe] {len(training)} training and {len(held)} held-out source presentations',flush=True)
    if set(case.axis for case in held)!={'profile','environment','external'}:
        raise ValueError('Held-out test must cover all three factual fields')
    if {key for case in held for key in case.source_ids} & provided:
        raise ValueError('Source overlap between training and held-out evaluation')
    if {key for case in held for key in case.source_ids} & previous_sources:
        raise ValueError('Fresh test reuses sources examined in the initial probe')
    if any((case.axis,case.expected.casefold()) in known for case in held):
        raise ValueError('Held-out test contains a value seen by the adapter')
    torch.set_num_threads(4)
    generator=Generator(checkpoint,tokenizer_path,'cpu')
    assert generator.checkpoint_sha256==PARENT
    generator.model.eval().requires_grad_(False)
    train_features,skipped=encode_cases(generator.model,generator.tokenizer,training,supervised=True)
    if not train_features:
        raise ValueError('No training spans align with native tokenizer')
    held_features,_=encode_cases(generator.model,generator.tokenizer,held)
    print(f'[Copy probe] {len(train_features)} aligned training and {len(held_features)} held-out examples',flush=True)
    torch.manual_seed(417)
    head=EvidencePointer(generator.config.hidden_size).eval()
    baseline=evaluate_pointer(head,held_features,typed=typed)
    learned=fit_pointer(train_features,generator.config.hidden_size,typed=typed)
    measured=evaluate_pointer(learned,held_features,typed=typed)
    pair_rate=measured['correct_pairs']/measured['pairs']
    per_axis=all(v['passed']/v['cases']>=TARGET for v in measured['by_axis'].values())
    assert sha(checkpoint)==PARENT
    result={'scope':'experimental explicit-source span generation; not raw Transformer free-text generation',
            'checkpoint_sha256':PARENT,'training_examples':len(train_features),'unaligned_training':skipped,
            'heldout_split':('development validation plus unused GBIF IDs outside the locked test' if typed else
                             'development validation, excluding prior CPU probe pairs and adapter training values/sources'),
            'complete_value_boundaries':typed,'excluded_prior_probe_sources':len(previous_sources),
            'target':TARGET,'heldout_pair_rate':pair_rate,
            'copy_probe_passed':pair_rate>=TARGET and per_axis,
            'native_release_eligible':False,'packaged':False,
            'baseline':baseline,'candidate':measured}
    if generate or constrained:
        from .source_copy_generation import evaluate_generation

        if generate:
            result['native_generation'] = evaluate_generation(
                generator, learned, held_features,
                typed=typed, constrained=False
            )

        if constrained:
            result['constrained_generation'] = evaluate_generation(
                generator, learned, held_features,
                typed=typed, constrained=True
            )

        assert sha(checkpoint) == PARENT

    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset',type=Path,default=Path('datasets/stac-grounding-80-v1'))
    parser.add_argument('--checkpoint',type=Path,default=Path('artifacts/releases/stac-native-sft-v1-local/model.pt'))
    parser.add_argument('--tokenizer',type=Path,default=Path('artifacts/tokenizers/stac-tokenizer-v1.json'))
    parser.add_argument('--report',type=Path)
    parser.add_argument('--env-file',type=Path,help='Optional local PostgreSQL settings for the new typed holdout')
    parser.add_argument('--typed-probe',action='store_true',help='Use whole-field boundaries and a new development holdout')
    parser.add_argument('--generate',action='store_true',help='Score raw Transformer output conditioned on selected evidence')
    parser.add_argument('--constrained',action='store_true',help='Score only evidence-constrained continuations')
    parser.add_argument('--exclude-report',type=Path,help='Exclude previously evaluated target documents and values')
    args=parser.parse_args()
    if (args.constrained or args.exclude_report) and not args.typed_probe:
        parser.error('--constrained and --exclude-report require --typed-probe')
    if args.env_file:
        from .data import load_db_env
        load_db_env(args.env_file)
    result=run(args.dataset,args.checkpoint,args.tokenizer,typed=args.typed_probe,generate=args.generate,
               constrained=args.constrained,exclude_report=args.exclude_report)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        with args.report.open('x',encoding='utf-8') as out:
            json.dump(result,out,ensure_ascii=False,indent=2)
    brief={k:({name:value for name,value in v.items() if name!='predictions'}
              if k in ('baseline','candidate','native_generation','constrained_generation') else v)
           for k,v in result.items()}
    print(json.dumps(brief,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
