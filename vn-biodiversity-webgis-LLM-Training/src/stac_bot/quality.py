"""Auditable generation proxies and resumable early stopping, not ecological certification."""
from dataclasses import dataclass,asdict
from collections import Counter,defaultdict
import math,re


def cases_signature(examples):
    import hashlib,json
    cases=[{k:r.get(k) for k in ('entity_id','question','answer','evidence','kind','should_abstain')} for r in examples]
    for case,row in zip(cases,examples):
        if row.get('prompt_style'):case['prompt_style']=row['prompt_style']
        if row.get('required_sources'):case['required_sources']=row['required_sources']
        if row.get('case_id'):case['case_id']=row['case_id']
        if row.get('contrast_fact'):case['contrast_fact']=row['contrast_fact']
    return hashlib.sha256(json.dumps(cases,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def words(text):
    return re.findall(r'\w+',re.sub(r'\[\d+\]','',' '.join(text.casefold().split())))


def token_f1(prediction,reference):
    a,b=Counter(words(prediction)),Counter(words(reference));overlap=sum((a&b).values())
    if not a or not b:return float(a==b)
    return 2*overlap/(sum(a.values())+sum(b.values()))


def paragraph_quality(answer, row):
    """Check a source-derived target using complete, cited sentences and exact surface facts."""
    answer = answer.replace('\r\n', '\n').replace('\r', '\n')
    blocks = [part.strip() for part in re.split(r'\n[ \t]*\n', answer) if part.strip()]
    citation = re.compile(r'\[(\d+)\]')
    evidence = {item['number']: item for item in row['evidence']}

    def sentences(text):
        plain = citation.sub('', text).strip()
        return [part.strip() for part in re.split(r'(?<=[.!?])\s+', plain) if part.strip()]

    def facts(text):
        # Preserve signs, decimals, negation and punctuation. Whitespace and case are cosmetic.
        return ' '.join(text.casefold().split()).rstrip('.!?')

    expected = {}
    for block in re.split(r'\n[ \t]*\n', row['answer']):
        refs = {int(n) for n in citation.findall(block)}
        if len(refs) == 1 and refs <= evidence.keys():
            number = next(iter(refs))
            expected.setdefault(number, set()).update(facts(s) for s in sentences(block))

    identity = next((e for e in evidence.values() if e.get('source_field') == 'identity'), {})
    scientific_name = (identity.get('identity_fields') or {}).get('scientific_name')
    name_pattern = r'(?<!\w)' + re.escape(' '.join(scientific_name.casefold().split())) + r'(?!\w)' if scientific_name else None
    name_present = bool(name_pattern and re.search(name_pattern, ' '.join(answer.casefold().split())))
    covered = {number: set() for number in expected}
    seen = set()
    fragments = unsupported = 0
    repeated = False
    valid_blocks = 0
    for block in blocks:
        refs = {int(n) for n in citation.findall(block)}
        items = sentences(block)
        valid = bool(items and len(refs) == 1 and refs <= evidence.keys())
        if any(len(words(s)) < 4 or not s.endswith(('.', '!', '?')) for s in items) or not items:
            fragments += 1
            valid = False
        block_facts = []
        for sentence in items:
            key = facts(sentence)
            if key in seen or re.search(r'\b(\w+(?: \w+){0,7})(?: \1){2,}\b', ' '.join(words(sentence))):
                repeated = True
            seen.add(key)
            matches = [
                n for n in refs & evidence.keys()
                if key in expected.get(n, set())
                and (key in {facts(s) for s in sentences(evidence[n]['content'])}
                     or (evidence[n] == identity and name_pattern and re.search(name_pattern, key)))
            ]
            if not matches:
                unsupported += 1
                valid = False
            else:
                block_facts.extend((number, key) for number in matches)
        if valid:
            for number, key in block_facts:
                covered[number].add(key)
        valid_blocks += valid

    newline_loop = bool(re.search(r'\n(?:[ \t]*\n){2,}', answer))
    missing = [
        {'source_number': n, 'field': evidence[n].get('source_field'), 'missing_sentences': len(parts - covered[n])}
        for n, parts in expected.items() if parts - covered[n]
    ]
    reasons = []
    if not name_present:
        reasons.append('missing_scientific_name')
    if identity.get('number') not in covered or not covered[identity['number']]:
        reasons.append('identity_not_grounded')
    if newline_loop:
        reasons.append('excessive_blank_lines')
    if repeated:
        reasons.append('repeated_text')
    if fragments:
        reasons.append('incomplete_paragraph')
    if unsupported:
        reasons.append('sentence_not_verified_against_cited_target')
    if valid_blocks < 3 or valid_blocks != len(blocks):
        reasons.append('invalid_paragraph_structure')
    if missing or len(expected) < 3:
        reasons.append('incomplete_source_coverage')
    return {'passed': not reasons, 'reasons': reasons, 'scientific_name': scientific_name,
            'scientific_name_present': name_present, 'valid_paragraphs': valid_blocks,
            'covered_sentences': sum(map(len, covered.values())),
            'expected_sentences': sum(map(len, expected.values())), 'missing_sources': missing}


def generation_metrics(predictions,examples,finish_reasons=None):
    from .evaluate import score
    from .evidence_facts import fact_pattern
    from .grounded_answer import PROMPT_STYLE, validate_draft
    if len(predictions)!=len(examples) or not examples:raise ValueError('Aligned nonempty generation cases required')
    groups=defaultdict(list);exact=[];bad_numbers=0;invalid=0;repeated=0;refusals=[];paragraph=[]
    grounded=[]
    for index,(answer,row) in enumerate(zip(predictions,examples)):
        s=score(answer,row);exact.append(s['exact']);invalid+=s['invalid_citation'] or s['missing_citation'];repeated+=s['repeated']
        if row.get('prompt_style')==PROMPT_STYLE:
            finish = finish_reasons[index] if finish_reasons else 'eos'
            reason = validate_draft({'answer':answer,'sources':row['evidence'],'finish_reason':finish},
                                    required_sources=row['required_sources'])
            if reason is None and row.get('contrast_fact'):
                claim=re.sub(r'\[\d+\]','',answer)
                if not fact_pattern(row['contrast_fact']['value']).search(claim):
                    reason='missing_requested_fact'
            grounded.append({'index':index,'case_id':row.get('case_id',row['example_id']),
                             'kind':row['kind'],'passed':reason is None,'reason':reason,'finish_reason':finish})
        if row.get('should_abstain'):refusals.append(s['exact']);continue
        groups[row.get('kind','unknown')].append(token_f1(answer,row['answer']))
        numbers=lambda t:set(re.findall(r'(?<!\w)-?\d+(?:[.,]\d+)?',re.sub(r'\[\d+\]','',t)))
        supported=' '.join(e['content'] for e in row['evidence'])+' '+row['question']
        bad_numbers+=bool(numbers(answer)-numbers(supported))
        if row.get('kind')=='paragraph_description':paragraph.append(paragraph_quality(answer,row))
    macro=sum(sum(v)/len(v) for v in groups.values())/len(groups) if groups else 0.0
    paragraph_f1=groups.get('paragraph_description')
    result = {'macro_answer_token_f1':macro,'paragraph_answer_token_f1':sum(paragraph_f1)/len(paragraph_f1) if paragraph_f1 else None,
            'answer_f1_by_kind':{k:sum(v)/len(v) for k,v in groups.items()},
            'exact_by_case':exact,'invalid_or_missing_citations':invalid,'repeated':repeated,
            'answers_with_unsupported_numbers':bad_numbers,'refusal_accuracy':sum(refusals)/len(refusals) if refusals else None,
            'paragraph_completion_rate':sum(p['passed'] for p in paragraph)/len(paragraph) if paragraph else None,
            'paragraph_quality_cases':paragraph,'cases':len(examples),
            'scope':'lexical/source-reading diagnostics, not semantic or expert ecological certification'}
    if grounded:
        result['grounded_cases'] = grounded
        result['grounded_focus_passes'] = sum(case['passed'] for case in grounded if case['kind']!='paragraph_description')
        result['grounded_total_passes'] = sum(case['passed'] for case in grounded)
    return result


def compare_grounded(before, after):
    a,b=before['grounded_cases'],after['grounded_cases']
    if not a or [case['case_id'] for case in a]!=[case['case_id'] for case in b]:
        raise ValueError('Grounded comparison suites differ')
    lost=[x['case_id'] for x,y in zip(a,b) if x['passed'] and not y['passed']]
    gains=[y['case_id'] for x,y in zip(a,b) if not x['passed'] and y['passed']]
    safe=not lost and all(after[k]<=before[k] for k in
                         ('invalid_or_missing_citations','repeated','answers_with_unsupported_numbers'))
    refusal=before.get('refusal_accuracy')
    if refusal is not None:
        safe=safe and after.get('refusal_accuracy') is not None and after['refusal_accuracy']>=refusal
    return {'safe':safe,'gained':gains,'lost':lost,'before':before['grounded_total_passes'],
            'after':after['grounded_total_passes'],'cases':len(a)}


@dataclass(frozen=True)
class SFTPolicy:
    learning_rate:float=5e-6
    weight_decay:float=0.01
    warmup_ratio:float=0.05
    gradient_clip:float=1.0
    gradient_accumulation:int=4
    max_epochs:float=2.0
    eval_every:int=250
    patience:int=4
    min_delta:float=0.002
    generation_budget:int=192
    generation_validation_limit:int=128
    min_paragraph_share:float=0.25

    def __post_init__(self):
        if (not 0<self.learning_rate<=1e-3 or self.weight_decay<0 or not 0<=self.warmup_ratio<1 or
            min(self.gradient_clip,self.gradient_accumulation,self.max_epochs,self.eval_every,self.patience,self.generation_validation_limit)<=0 or
            self.min_delta<0 or not 1<=self.generation_budget<=256 or not 0<=self.min_paragraph_share<=1):raise ValueError('Invalid SFT policy')

    def to_dict(self):return asdict(self)


class EarlyStop:
    def __init__(self,baseline,patience=4,min_delta=0.002,state=None):
        if patience<1 or min_delta<0:raise ValueError('Invalid patience/threshold')
        self.baseline=baseline;self.patience=patience;self.min_delta=min_delta
        initial=baseline.get('paragraph_answer_token_f1')
        if 'grounded_focus_passes' in baseline:
            initial=baseline['grounded_focus_passes']
        self.state=state or {'best_metric':initial if initial is not None else baseline['macro_answer_token_f1'],'bad_evaluations':0,'evaluations':0,'best_step':0}

    def observe(self,metrics,step):
        if 'grounded_focus_passes' in self.baseline:
            comparison=compare_grounded(self.baseline,metrics)
            return self.update(metrics['grounded_focus_passes'], comparison['safe'], step)
        value=metrics.get('paragraph_answer_token_f1')
        if value is None:value=metrics['macro_answer_token_f1']
        if not math.isfinite(value):raise ValueError('Non-finite generation metric')
        if len(metrics['exact_by_case'])!=len(self.baseline['exact_by_case']):raise ValueError('Frozen validation cases changed')
        lost=any(a and not b for a,b in zip(self.baseline['exact_by_case'],metrics['exact_by_case']))
        safe=not lost and all(metrics[k]<=self.baseline[k] for k in ('invalid_or_missing_citations','repeated','answers_with_unsupported_numbers'))
        for key in ('refusal_accuracy','paragraph_completion_rate'):
            before=self.baseline.get(key);after=metrics.get(key)
            if before is not None and (after is None or after<before):safe=False
        if metrics.get('paragraph_completion_rate') is not None and metrics['paragraph_completion_rate']<0.5:safe=False
        return self.update(value,safe,step)

    def update(self,value,safe,step):
        improved=safe and value>self.state['best_metric']+self.min_delta
        self.state['evaluations']+=1
        if improved:self.state.update(best_metric=value,bad_evaluations=0,best_step=step)
        else:self.state['bad_evaluations']+=1
        return {'improved':improved,'safe_against_parent':safe,'stop':self.state['bad_evaluations']>=self.patience,
                'patience_unit':'consecutive generation evaluations without eligible improvement',**self.state}
