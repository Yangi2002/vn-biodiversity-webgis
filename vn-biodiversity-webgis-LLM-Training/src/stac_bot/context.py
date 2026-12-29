"""Question-based source ordering and auditable excerpts, without gold answers."""
import hashlib,re
from .train import render_prompt

FIELD_TERMS={
    'dac_diem_nhan_dang':('đặc điểm nhận dạng','hình thái'),
    'sinh_hoc_sinh_thai':('sinh học','sinh thái','sinh cảnh'),
    'cong_dung':('công dụng','giá trị','sử dụng'),
    'biological_ecology':('sinh học','sinh thái'),
    'habitat':('sinh cảnh','nơi sống'),
    'phan_bo':('phân bố','ở đâu'),
    'distribution_vietnam':('phân bố','ở đâu'),
    'threats':('mối đe dọa','đe dọa'),
    'bien_phap_bao_ve':('biện pháp','bảo vệ','bảo tồn'),
    'protection_measures':('biện pháp','bảo vệ','bảo tồn'),
    'da_dang_sinh_hoc':('đa dạng sinh học',),
    'he_thuc_vat':('thực vật',),'he_dong_vat':('động vật',),
    'vegetation_cover':('thảm thực vật',),'ecological_status':('hiện trạng sinh thái',),
}


def priority(question,doc):
    q=question.casefold();identifier=str(doc.get('document_id') or '');field=doc.get('source_field') or identifier.rsplit(':',1)[-1]
    score=0
    for name,terms in FIELD_TERMS.items():
        if field==name and any(term in q for term in terms):score+=30
    if doc.get('variable'):
        score+=100 if re.search(r'(?<!\w)'+re.escape(doc['variable'].casefold())+r'(?!\w)',q) else -15
        aliases={'precipitation':('mưa',),'temperature_2m':('nhiệt độ',),'volumetric_soil_water_layer_1':('độ ẩm đất',),
                 'trees':('cây thân gỗ','lớp phủ','rừng'),'water':('mặt nước','lớp phủ')}
        if any(t in q for key,terms in aliases.items() if key in doc['variable'].casefold() for t in terms):score+=100
    if any(term in q for term in ('sách đỏ','phân hạng')):
        if ':redlist:' in identifier or doc.get('source_name') in {'vnredlist_profiles','IUCN Red List'}:score+=40
    if identifier.endswith(':identity'):score+=40 if 'tên khoa học' in q or 'tên việt' in q else -30
    if doc.get('group')=='occurrence':score+=20 if any(t in q for t in ('ghi nhận','xuất hiện','ở đâu')) else -15
    if doc.get('group')=='area':score+=15 if any(t in q for t in ('khu bảo tồn','vườn quốc gia','đa dạng sinh học')) else -10
    return score


def excerpt(question,doc,tokenizer):
    text=doc['content'];copy=dict(doc)
    if doc.get('variable'):
        if 'value' in doc and 'availability' in doc:
            copy['content']=(f"Vùng {doc.get('region_key')}; {doc['variable']}: {doc['value']} {doc.get('unit')}; trạng thái {doc['availability']}; "
                f"lý do thiếu {doc.get('missing_reason')}; phạm vi {doc.get('spatial_support')}; "
                f"kỳ {doc.get('period_start')}–{doc.get('period_end')}; tham chiếu tĩnh {doc.get('static_reference')}, "
                f"{doc.get('reference_start')}–{doc.get('reference_end')}.")
        if copy['content']!=text:copy['context_transform']='structured GEE formatting; original_content retained'
    elif len(tokenizer.encode(text).ids)>120:
        pieces=[];offset=0
        words={w for w in re.findall(r'\w+',question.casefold()) if len(w)>3}
        for sentence in re.split(r'(?<=[.!?])\s+',text):
            start=text.find(sentence,offset);offset=start+len(sentence)
            if sentence.strip().endswith(('.','!','?')) and 8<=len(tokenizer.encode(sentence).ids)<=120:
                overlap=len(words & set(re.findall(r'\w+',sentence.casefold())))
                pieces.append((-overlap,start,sentence))
        if pieces:
            _,start,sentence=min(pieces)
            copy.update(content=sentence,excerpt_start=start,excerpt_end=start+len(sentence),context_transform='complete source sentence')
    if copy['content']!=text:
        copy['original_content']=text;copy['original_content_sha256']=hashlib.sha256(text.encode()).hexdigest()
    return copy


def pack(question,documents,tokenizer,context=512,budget=96,*,prompt_style=None):
    ordered=(enumerate(documents) if prompt_style=='grounded_assistant_v1' else
             sorted(enumerate(documents),key=lambda pair:(-priority(question,pair[1]),pair[0])))
    selected=[];omitted=[];seen=set()
    for _,doc in ordered:
        if not isinstance(doc.get('content'),str) or not doc['content'].strip():continue
        candidate=excerpt(question,doc,tokenizer);normal=' '.join(candidate['content'].casefold().split())
        if normal in seen:continue
        seen.add(normal);candidate['number']=len(selected)+1
        if len(tokenizer.encode(render_prompt(question,selected+[candidate],prompt_style)).ids)+budget<=context:selected.append(candidate)
        else:omitted.append(doc.get('document_id'))
    return selected,omitted
