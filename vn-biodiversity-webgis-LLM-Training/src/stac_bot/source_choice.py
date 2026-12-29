"""Score eligible evidence with the native Transformer and render only cited source text."""
from collections import defaultdict
import re

import torch
from torch import nn
from torch.nn import functional as F


FIELDS = {'identity': 'định danh loài', 'dac_diem_nhan_dang': 'đặc điểm nhận dạng',
          'sinh_hoc_sinh_thai': 'sinh cảnh và sinh thái', 'phan_bo': 'phân bố'}
FEATURE_VERSION = 'native-source-choice-v1'


def document_slot(document):
    group = document.get('group')
    if group == 'environment' and document.get('variable_key'):
        periods = tuple(sorted({(r['period_start'],r['period_end'],r.get('spatial_support') or '',r.get('region_key') or '')
                                for r in document.get('measurement_records',())}))
        return group, document['variable_key'], periods
    if group == 'occurrence':
        return group, document.get('document_id'), ()
    if group == 'species' and document.get('source_field') in FIELDS:
        return group, document['source_field'], ()
    if group == 'missing':
        return group, document.get('variable_key') or 'availability', ()
    return None


def request_text(question, document, subject=None):
    slot = document_slot(document)
    if not slot:
        raise ValueError('Evidence needs an explicit source slot')
    group, field, periods = slot
    if group == 'environment':
        field = document.get('title',field).split(' · ')[0]
    elif group == 'species':
        field = FIELDS[field]
    elif group == 'occurrence':
        field = 'bản ghi trong vùng khoanh' if str(field).startswith('map:area:') else 'điểm ghi nhận GBIF'
    else:
        field = 'trạng thái thiếu số liệu'
    window = ', '.join(dict.fromkeys(f'{first} đến trước {last}' for first,last,*_ in periods))
    scope = ' · '.join(filter(None,(field,subject,window)))
    return f'Câu hỏi: {question[:600]}\nPhạm vi hồ sơ: {scope}'


def _features(texts, model, tokenizer, device):
    from .decode import step

    tokens = [tokenizer.encode(text).ids[:min(224, model.config.context_length)] for text in texts]
    if any(not line for line in tokens):
        raise ValueError('Cannot encode an empty evidence feature')
    pad = tokenizer.token_to_id('<pad>')
    result=[]
    with torch.no_grad():
        for start in range(0,len(tokens),12):
            batch=tokens[start:start+12]
            width=max(map(len,batch))
            ids=torch.full((len(batch),width),pad,dtype=torch.long,device=device)
            lengths=torch.tensor([len(line) for line in batch],device=device)
            for index,line in enumerate(batch):
                ids[index,:len(line)]=torch.tensor(line,device=device)
            positions=torch.arange(width,device=device).expand_as(ids)
            valid=positions<lengths[:,None]
            hidden,_=step(model,ids,positions,valid)
            pooled=(hidden*valid.unsqueeze(-1)).sum(1)/lengths.unsqueeze(-1)
            result.append(F.normalize(pooled,dim=-1).cpu())
    return torch.cat(result)


def _words(text):
    return set(re.findall(r'[\w-]+',text.casefold()))


def choice_features(examples, model, tokenizer, device):
    """Precompute native hidden states. The trained adapter never changes model.pt."""
    text_keys=list(dict.fromkeys(text for request,docs in examples
                                for text in (request,*(f"Nguồn: {doc['content']}" for doc in docs))))
    vectors=dict(zip(text_keys,_features(text_keys,model,tokenizer,device)))
    features=[]
    for request,documents in examples:
        query=vectors[request]
        comparison=[]
        question_terms=_words(request)
        dates=set(re.findall(r'\b\d{4}-\d{2}-\d{2}\b',request))
        for document in documents:
            content=document['content']
            source=vectors['Nguồn: '+content]
            overlap=len(question_terms&_words(content))/max(1,len(question_terms))
            date_overlap=len(dates&set(re.findall(r'\b\d{4}-\d{2}-\d{2}\b',content)))/max(1,len(dates))
            comparison.append(torch.cat((query*source,(query-source).abs(),
                                         torch.tensor([overlap,date_overlap]))))
        features.append(torch.stack(comparison))
    return features


class SourceChoice(nn.Module):
    def __init__(self,hidden_size):
        super().__init__()
        self.hidden_size=hidden_size
        self.correction=nn.Linear(2*hidden_size+2,1,bias=False)
        nn.init.zeros_(self.correction.weight)

    def forward(self, features):
        base=features[...,:self.hidden_size].sum(-1)
        return base+self.correction(features).squeeze(-1)


def load_selector(path, generator, tokenizer_path):
    from .dataset import sha

    state=torch.load(path,map_location='cpu',weights_only=True)
    if (state.get('kind')!=FEATURE_VERSION or not state.get('validated') or
            state.get('parent_sha256')!=generator.checkpoint_sha256 or
            state.get('tokenizer_sha256')!=sha(tokenizer_path)):
        raise ValueError('Source selector lineage differs from the serving checkpoint')
    selector=SourceChoice(generator.config.hidden_size).eval()
    selector.load_state_dict(state['state'])
    return selector


def cited_selection(documents):
    texts=set()
    selected=[]
    for document in documents:
        content=' '.join(document['content'].split())
        if content and content not in texts:
            texts.add(content)
            selected.append({**document,'content':content,'number':len(selected)+1})
    return '\n\n'.join(f"{doc['content']} [{doc['number']}]" for doc in selected), selected


def scoped_reply(generator, question, documents, fallback, *, required_groups=(), required_variables=()):
    """Copy scoped facts and use an adapter only for alternatives within the same confirmed slot."""
    from .grounded_answer import validate_draft

    if not documents or len(documents)>12 or any(document_slot(doc) is None for doc in documents):
        return fallback
    groups=defaultdict(list)
    for doc in documents:
        slot=document_slot(doc)
        if doc.get('group')=='environment':
            # Different approved providers or point-vs-area support can carry separate facts.
            slot=(*slot,doc.get('source_name'),doc.get('source_url'))
        if doc.get('group')=='species':
            slot=(*slot,doc.get('entity_id'))
        groups[slot].append(doc)
    chosen=[]
    selector=getattr(generator,'source_selector',None)
    ranked=0
    for candidates in groups.values():
        best=0
        if selector is not None and len(candidates)>1:
            examples=[(request_text(question,candidates[0]),candidates)]
            features=choice_features(examples,generator.model,generator.tokenizer,generator.device)[0]
            with torch.no_grad():
                best=int(selector(features).argmax())
            ranked+=1
        chosen.append(candidates[best])
    text,sources=cited_selection(chosen)
    if validate_draft({'answer':text,'sources':sources},required_groups=required_groups,
                      required_variables=required_variables):
        return fallback
    return {**fallback,'answer':text,'sources':sources,'status':'generated','citation_numbers_valid':True,
            'answer_origin':'evidence_policy','raw_answer':None,'model_inference_executed':bool(ranked),
            'finish_reason':'scoped_evidence','groundedness_verified':True,'omitted_document_ids':[],'details':[],
            'answer_diagnostics':{'method':'scoped source selection','native_ranked_slots':ranked}}
