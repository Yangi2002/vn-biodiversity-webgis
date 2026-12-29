"""Evaluate raw native continuation conditioned on a learned evidence pointer."""

import re
from collections import Counter, defaultdict

from .decode import greedy_batch
from .evidence_facts import fact_pattern
from .grounded_answer import GENERATION_BUDGET, render_grounded_prompt, validate_draft
from .grounding_gate import TARGET
from .source_copy import read_span


def generation_input(request, selected, value):
    """Bind the proposed value to its source without filling in the answer."""
    _,text=request.sources[selected]
    if not value or value not in text:
        raise ValueError('Expected a copied value from the selected source')
    sources=[{'number':1,'group':'external','document_id':'pointer-selected','content':text}]
    question=f'{request.question}\nGiá trị tìm được trong nguồn [1]: {value}.'
    return render_grounded_prompt(question,sources),sources


def score_generated(case, selected, answer, sources, finish_reason):
    if selected is None:
        return 'no_pointer_prediction'
    if selected!=case.source_index:
        return 'wrong_source_selected'
    reason=validate_draft({'answer':answer,'sources':sources,'finish_reason':finish_reason},
                          required_sources=['pointer-selected'])
    if reason:
        return reason
    plain=re.sub(r'\[\d+\]','',answer)
    if not fact_pattern(case.expected).search(plain):
        return 'missing_requested_fact'
    if case.axis=='environment':
        source=case.request.sources[selected][1]
        dates=re.findall(r'\b\d{4}-\d{2}-\d{2}\b',source)
        units=re.search(re.escape(case.expected)+r'\s+(.+?)\s+từ \d{4}-\d{2}-\d{2}',source)
        if any(day not in plain for day in dates) or (units and units[1] not in plain):
            return 'missing_measurement_period_or_unit'
    return None


def evaluate_generation(generator, head, examples, *, typed, constrained=False):
    if not examples:
        raise ValueError('Empty held-out source suite')
    ready=[]
    predictions=[]
    pairs=defaultdict(list)
    totals=Counter()
    passed=Counter()
    forced=0
    ranked=0

    def record(case, selected, answer, sources, finish):
        reason=score_generated(case,selected,answer,sources,finish)
        totals[case.axis]+=1
        passed[case.axis]+=reason is None
        predictions.append({'question':case.request.question,'axis':case.axis,'pair':case.pair,
                            'expected_value':case.expected,'answer':answer,'reason':reason,
                            'expected_source':case.source_ids[case.source_index],
                            'selected_source':case.source_ids[selected] if selected is not None else None})
        pairs[case.pair].append((reason is None,answer))

    for case,features,refs,offsets,_ in examples:
        selected,value=read_span(head,case.request,features,refs,offsets,typed=typed)
        if selected is None:
            record(case,None,'',[],'not_generated')
            continue
        prompt,sources=generation_input(case.request,selected,value)
        if constrained:
            from .constrained_answer import continuations, decode_choices
            choices=continuations(sources[0],value,measurement=case.axis=='environment')
            forced+=len(choices)==1
            ranked+=len(choices)>1
            answer=decode_choices(generator,prompt,choices)
            record(case,selected,answer,sources,'eos')
            continue
        prefix=generator.tokenizer.encode(prompt).ids
        if len(prefix)+GENERATION_BUDGET>generator.config.context_length:
            raise ValueError('Pointer-conditioned prompt exceeds native context')
        ready.append((case,selected,sources,prefix))

    for start in range(0,len(ready),8):
        batch=ready[start:start+8]
        generated=greedy_batch(generator.model,[row[3] for row in batch],
                               generator.tokenizer.token_to_id('<eos>'),
                               generator.tokenizer.token_to_id('<pad>'),GENERATION_BUDGET,generator.device)
        for (case,selected,sources,_),(tokens,finish) in zip(batch,generated,strict=True):
            answer=generator.tokenizer.decode(tokens,skip_special_tokens=True).strip()
            record(case,selected,answer,sources,'token_limit' if finish=='limit' else finish)
        print(f'[Raw generation] {min(start+8,len(ready))}/{len(ready)}',flush=True)
    correct_pairs=sum(len(pair)==2 and all(ok for ok,_ in pair) and pair[0][1]!=pair[1][1]
                      for pair in pairs.values())
    rate=sum(passed.values())/len(examples)
    pair_rate=correct_pairs/len(pairs)
    by_axis={axis:{'passed':passed[axis],'cases':count} for axis,count in sorted(totals.items())}
    return {'cases':len(examples),'passed_cases':sum(passed.values()),'rate':rate,'target':TARGET,
            'pairs':len(pairs),'passed_pairs':correct_pairs,'pair_rate':pair_rate,'by_axis':by_axis,
            'probe_passed':rate>=TARGET and pair_rate>=TARGET and all(
                v['passed']/v['cases']>=TARGET for v in by_axis.values()),
            'failure_reasons':dict(Counter(r['reason'] for r in predictions if r['reason'])),
            'origin':'evidence-constrained continuation' if constrained else 'raw native Transformer continuation; no fallback',
            'forced_continuations':forced,'native_ranked_continuations':ranked,
            'predictions':predictions}
