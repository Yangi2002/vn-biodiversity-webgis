"""Restrict native decoding to complete, cited continuations licensed by selected evidence."""

import re

from .evidence_facts import fact_pattern
from .grounded_answer import validate_draft


def continuations(source, value, *, measurement=False):
    """Admit intact source sentences; never complete a fact with model-generated tokens."""
    text=' '.join(source['content'].split())
    clauses=[part for part in re.split(r'(?<=[.!?])\s+',text) if part.endswith(('.', '!', '?'))]
    if text.endswith(('.', '!', '?')) and text not in clauses:
        clauses.append(text)
    results=[]
    for clause in clauses:
        if not fact_pattern(value).search(clause):
            continue
        if measurement and clause!=text:
            continue
        answer=f'{clause} [{source["number"]}]'
        if not validate_draft({'answer':answer,'sources':[source],'finish_reason':'eos'},
                              required_sources=[source['document_id']]):
            results.append(answer)
    return list(dict.fromkeys(results))


def decode_choices(generator, prompt, choices):
    """Use native sequence likelihood to choose among legal token continuations."""
    import torch
    from torch.nn import functional as F

    if not choices:
        return ''
    if len(choices)==1:
        # Every answer token is forced by the evidence at this point.
        return choices[0]
    tokenizer=generator.tokenizer
    prefix=tokenizer.encode(prompt).ids
    eos=tokenizer.token_to_id('<eos>')
    pad=tokenizer.token_to_id('<pad>')
    targets=[tokenizer.encode(' '+text).ids+[eos] for text in choices]
    width=len(prefix)+max(map(len,targets))-1
    if width>generator.config.context_length:
        raise ValueError('Constrained source continuation exceeds the native context')
    x=torch.full((len(choices),width),pad,dtype=torch.long,device=generator.device)
    for i,target in enumerate(targets):
        ids=prefix+target[:-1]
        x[i,:len(ids)]=torch.as_tensor(ids,device=x.device)
    with torch.inference_mode():
        logits,_=generator.model(x)
        probabilities=F.log_softmax(logits,dim=-1)
        scores=[probabilities[i,len(prefix)-1:len(prefix)-1+len(target)]
                .gather(1,torch.as_tensor(target,device=x.device)[:,None]).mean()
                for i,target in enumerate(targets)]
    return choices[int(torch.stack(scores).argmax())]
