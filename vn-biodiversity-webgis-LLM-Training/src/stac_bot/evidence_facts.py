"""Identify the answer field in a source swap and supervise its complete token span."""

import re
from dataclasses import dataclass


def source_fact(row, axis=None):
    """Read the requested value from the pinned evidence metadata."""
    doc, = row['evidence']
    axis = axis or row['quality_axis']
    if axis=='profile':
        value=(doc.get('identity_fields') or {}).get('scientific_name')
    elif axis=='external':
        hit=re.fullmatch(r'gbif:taxon:(\d+)',doc.get('key',''))
        value=hit[1] if hit else None
    elif axis=='environment':
        measurement, = doc['measurement_records']
        value=format(measurement['value'],'.4g').replace('.',',')
    else:
        raise ValueError('Unsupported evidence-swap field')
    if not value or not fact_pattern(value).search(doc['content']):
        raise ValueError('Requested value is not supported by the source')
    return value


def fact_pattern(value):
    """Match a finite value or scientific name without accepting a substring of another."""
    if re.fullmatch(r'[+-]?\d+(?:[,.]\d+)?(?:e[+-]?\d+)?',value,re.I):
        text=re.escape(value).replace(',',r'[,.]').replace(r'\.',r'[,.]')
        return re.compile(r'(?<![\w.,+−-])'+text+r'(?!\w|[.,]\d)',re.I)
    return re.compile(r'(?<!\w)'+r'\s+'.join(map(re.escape,value.split()))+r'(?!\w)',re.I)


@dataclass(frozen=True)
class FactContrast:
    positive: tuple[tuple[int,int],...]
    negative_ids: tuple[int,...]
    negative: tuple[tuple[int,int],...]


def prepare_contrast(encoding, row, tokenizer):
    fields=row['contrast_fact']
    if source_fact(row)!=fields['value'] or fields['value']==fields['alternative']:
        raise ValueError('Evidence swap fact mismatch')
    answer=' '+row['answer'].strip()
    claims=re.sub(r'\[\d+\]',lambda hit:' '*len(hit[0]),answer)
    spans=list(fact_pattern(fields['value']).finditer(claims))
    if len(spans) > 1 and row.get('quality_axis') == 'profile':
        # Some Vietnamese common names repeat the Latin name before the actual field.
        spans = [span for span in spans
                 if claims[:span.start()].casefold().rstrip().endswith('có tên khoa học là')]
    if len(spans)!=1:
        raise ValueError('The supervised answer must contain the requested field once')
    start,end=spans[0].span()
    value=fields['alternative']
    wrong=answer[:start]+value+answer[end:]
    right_enc=tokenizer.encode(answer)
    wrong_enc=tokenizer.encode(wrong)
    shift=next(i for i,label in enumerate(encoding['labels']) if label!=-100)
    if encoding['labels'][shift:shift+len(right_enc.ids)]!=right_enc.ids:
        raise ValueError('Fact token offsets do not match the SFT labels')

    def bounds(encoded, stop):
        offsets=encoded.offsets
        first=next(i for i,(left,right) in enumerate(offsets) if left<stop and right>start)
        last=next((i for i,(left,_) in enumerate(offsets) if left>=stop),len(offsets))
        # A boundary makes 0 distinguishable from 0,01228 and 0,47 from 0,4748.
        return first,last

    r0,r1=bounds(right_enc,end)
    w0,w1=bounds(wrong_enc,start+len(value))
    if r0!=w0 or right_enc.ids[:r0]!=wrong_enc.ids[:w0]:
        raise ValueError('Tokenization changed upstream of the requested fact')
    while r0<=r1 and w0<=w1:
        right_token=right_enc.ids[r0] if r0<len(right_enc.ids) else tokenizer.token_to_id('<eos>')
        wrong_token=wrong_enc.ids[w0] if w0<len(wrong_enc.ids) else tokenizer.token_to_id('<eos>')
        if right_token!=wrong_token:
            break
        r0+=1
        w0+=1
    if r0>r1 or w0>w1:
        raise ValueError('Paired facts do not diverge within the supervised span and boundary')

    def targets(encoded, first, last):
        tokens=[*encoded.ids,tokenizer.token_to_id('<eos>')]
        return tuple((shift+i,tokens[i]) for i in range(first,last+1))

    ids=tuple(encoding['input_ids'][:shift+1])+tuple(wrong_enc.ids[:w1])
    return FactContrast(targets(right_enc,r0,r1),ids,targets(wrong_enc,w0,w1))


def sequence_contrast_loss(model, logits, specs, pad):
    """Rank correct and swapped values under the same source, conditioning on each token prefix."""
    import torch
    from torch.nn import functional as F

    selected=[(i,spec) for i,spec in enumerate(specs) if spec is not None]
    if not selected:
        raise ValueError('Sequence contrast requires at least one paired fact')
    if max(len(spec.negative_ids) for _,spec in selected)>model.config.context_length:
        raise ValueError('Negative fact exceeds the model context')
    staging=torch.full((len(selected),max(len(s.negative_ids) for _,s in selected)),
                       pad,dtype=torch.long,device=logits.device)
    for index,(_,spec) in enumerate(selected):
        staging[index,:len(spec.negative_ids)]=torch.as_tensor(spec.negative_ids,device=logits.device)
    negative_logits,_=model(staging)

    def mean_log_probability(scores, targets):
        positions,tokens=zip(*targets)
        selected_scores=scores[list(positions)]
        token_ids=torch.as_tensor(tokens,device=scores.device)
        return -F.cross_entropy(selected_scores,token_ids,reduction='mean')

    positives,differences=[],[]
    for j,(i,spec) in enumerate(selected):
        positive=mean_log_probability(logits[i],spec.positive)
        negative=mean_log_probability(negative_logits[j],spec.negative)
        positives.append(positive)
        differences.append(positive-negative)
    gaps=torch.stack(differences)
    # Whole-answer likelihood otherwise gives common prose many more targets than the fact.
    fact_nll=-torch.stack(positives).mean()
    return F.softplus(1-gaps).mean()+0.5*fact_nll,gaps
