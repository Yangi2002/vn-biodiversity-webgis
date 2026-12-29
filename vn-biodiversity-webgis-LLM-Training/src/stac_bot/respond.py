"""Source-extractive answers, explicitly distinct from native model generations."""
import re
from .context import pack


def source_answer(question,documents,tokenizer, *, compose=False):
    from .context import priority
    sections={'identity':'Tên loài','dac_diem_nhan_dang':'Đặc điểm nhận dạng','identification':'Đặc điểm nhận dạng',
              'sinh_hoc_sinh_thai':'Sinh học và sinh cảnh','biological_ecology':'Sinh học và sinh cảnh',
              'phan_bo':'Phân bố','distribution_vietnam':'Phân bố','redlist_category':'Tình trạng bảo tồn',
              'phan_hang':'Phân hạng trong nguồn','tinh_trang':'Hiện trạng và mối đe dọa','threats':'Mối đe dọa',
              'bien_phap_bao_ve':'Biện pháp bảo vệ','protection_measures':'Biện pháp bảo vệ',
              'cong_dung':'Công dụng','habitat':'Sinh cảnh'}
    overview=bool(re.search(r'thông tin|giới thiệu|chi tiết|tổng quan',question,re.I))
    selected=[];headings=[];seen=set();used_headings=set()
    ordered=sorted(enumerate(documents),key=lambda p:(-priority(question,p[1]),p[0]))
    if overview:
        rank={k:i for i,k in enumerate(sections)}
        ordered=sorted(enumerate(documents),key=lambda p:(rank.get(p[1].get('source_field') or str(p[1].get('document_id','')).rsplit(':',1)[-1],999),p[0]))
    for _,doc in ordered:
        field=doc.get('source_field') or str(doc.get('document_id','')).rsplit(':',1)[-1]
        title=sections.get(field)
        if overview and not title:continue
        title=title or str(doc.get('variable') or doc.get('title') or 'Thông tin từ nguồn')
        if overview and title in used_headings:continue
        text=str(doc.get('content') or '').strip()
        if not text or len(text.split())<4 or text.casefold() in seen:continue
        # This path does not invoke the model: the model's 512-token window is irrelevant here.
        if len(tokenizer.encode(text).ids)>300:
            sentences=re.split(r'(?<=[.!?])\s+',text);keep=[]
            for sentence in sentences:
                if len(tokenizer.encode(' '.join(keep+[sentence])).ids)>300:break
                keep.append(sentence)
            if not keep:continue
            text=' '.join(keep)
        seen.add(text.casefold());used_headings.add(title)
        selected.append({**doc,'content':text,'number':len(selected)+1,'title':doc.get('title') or title,
                         **({'original_content':doc['content'],'context_transform':'complete sentences for display'} if text!=doc['content'] else {})})
        headings.append(title)
        if len(selected)>=(7 if overview and re.search(r'đầy đủ|toàn diện|chi tiết',question,re.I)
                           else 5 if overview and compose else 7 if overview else 4):break
    omitted=[d.get('document_id') for d in documents if d.get('document_id') not in {e.get('document_id') for e in selected}]
    if not selected:return {'status':'insufficient_evidence','answer':'Không đủ bằng chứng để trả lời.',
                            'sources':[],'answer_origin':'evidence_policy','raw_answer':None,
                            'model_inference_executed':False,'finish_reason':'no_evidence','citation_numbers_valid':True}
    sources=[{**d,'number':i+1} for i,d in enumerate(selected)]
    paragraphs=[]
    for i, document in enumerate(sources):
        content=document['content'].strip()
        identity=re.fullmatch(r'Tên Việt Nam: (.+); tên khoa học: (.+)\.',content)
        if compose and identity:
            content=f'{identity[1]} có tên khoa học là {identity[2]}.'
        elif compose and overview:
            content=f'{headings[i]}\n{content}'
        paragraphs.append(f'{content} [{i+1}]')
    text='\n\n'.join(paragraphs)
    return {'status':'generated','answer':text,'sources':sources,'answer_origin':'evidence_policy','raw_answer':None,
            'model_inference_executed':False,'finish_reason':'source_extraction','citation_numbers_valid':True,
            'omitted_document_ids':omitted,'groundedness_verified':False,
            'answer_diagnostics':{'method':'sectioned source excerpts; not a model-generated paraphrase'},
            'details':[{'title':headings[i],'content':d['content'],'source_number':i+1} for i,d in enumerate(sources)]}


def requests_statistics(question):
    return bool(re.search(r'bao nhiêu loài|số (?:lượng )?loài|thống kê.*loài',question,re.I))


def habitat_sources(bundle):
    species=bundle.get('species') or {}
    return [doc for doc in bundle['documents'] if doc.get('entity_id')=='species:'+species.get('id','')
            and (doc.get('source_field') or doc['document_id'].rsplit(':',1)[-1])
            in {'sinh_hoc_sinh_thai','habitat','biological_ecology'}]


def literature_answer(question, documents):
    from .literature import explicit_doi, requested_kind
    from .place_evidence import add_cited_section
    from .provider_evidence import doi_key
    from .rag import LITERATURE_SOURCES

    want=explicit_doi(question)
    requested=requested_kind(question)
    articles=[doc for doc in documents if doc.get('group')=='literature' and doc.get('source_name') in LITERATURE_SOURCES]
    if want:
        articles=[doc for doc in articles if doi_key(doc.get('doi') or (doc.get('metadata') or {}).get('doi'))==want]
    articles.sort(key=lambda doc:((doc.get('metadata') or {}).get('section_kind')!=requested if requested else False,
                                  doc.get('section') not in ('metadata','abstract','open_fulltext')))
    if not articles:
        return {'status':'insufficient_evidence','answer':'Kho truy xuất chưa tìm được tài liệu phù hợp với yêu cầu.',
                'sources':[],'answer_origin':'evidence_policy','finish_reason':'literature_coverage','citation_numbers_valid':True}
    reply={'status':'generated','answer':'Tài liệu khớp với yêu cầu trong kho truy xuất.',
           'sources':[],'answer_origin':'evidence_policy','finish_reason':'literature','citation_numbers_valid':True}
    labels={'metadata':'metadata thư mục','abstract':'abstract','open_fulltext':'toàn văn mở'}
    for article in articles[:5]:
        metadata=article.get('metadata') or {}
        doi=metadata.get('doi') or article.get('doi')
        kinds=['metadata']
        if metadata.get('has_abstract'):kinds.append('abstract')
        if metadata.get('has_open_fulltext'):kinds.append('open_fulltext')
        label=', '.join(labels[kind] for kind in kinds)
        availability=f'Kho hiện có {label}.' if metadata.get('section_kind') else 'Nguồn có thông tin thư mục.'
        title=(article.get('title') or article['source_name']).strip()
        content=f"{title}{f' (DOI {doi})' if doi else ''}. {availability}"
        if requested and requested==metadata.get('section_kind') and metadata.get('excerpt'):
            content+=f" Trích đoạn {labels[requested]}: {metadata['excerpt']}"
        elif requested and metadata.get('section_kind') and requested not in kinds:
            content+=f' Kho chưa có {labels[requested]} cho bài này.'
        add_cited_section(reply,[{**article,'title':title,'content':content}],heading='')
    return reply


def database_statistics():
    import psycopg
    from psycopg import sql
    from .retrieval import SPECIES_TABLES
    from .data import settings
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        counts={table:conn.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(schema),sql.Identifier(table))).fetchone()[0] for table in SPECIES_TABLES}
        union=sql.SQL(' UNION ALL ').join(sql.SQL("SELECT lower(trim(ten_latin)) AS name FROM {}.{} WHERE ten_latin IS NOT NULL AND trim(ten_latin)<>''").format(sql.Identifier(schema),sql.Identifier(table)) for table in SPECIES_TABLES)
        distinct=conn.execute(sql.SQL('SELECT count(DISTINCT name) FROM ({}) names').format(union)).fetchone()[0]
    total=sum(counts.values());doc={'number':1,'document_id':'database:species-inventory','title':'Thống kê sáu bảng hồ sơ loài',
                                  'source_name':'PostgreSQL scientific tables','source_url':None,'url':None,
                                  'content':f'{total} hồ sơ; {distinct} chuỗi tên khoa học khác nhau.'}
    return {'status':'generated','answer':f'Trong sáu bảng khoa học của CSDL hiện có {total} hồ sơ và {distinct} chuỗi tên khoa học khác nhau. Đây là thống kê dữ liệu đang lưu, chưa phải tổng số loài đã được công bố tại Việt Nam hay số taxon được chấp nhận sau đối chiếu đồng nghĩa. [1]',
            'sources':[doc],'answer_origin':'database_query','raw_answer':None,'model_inference_executed':False,
            'statistics':{'records_by_table':counts,'source_records':total,'distinct_scientific_name_strings':distinct},
            'finish_reason':'database_query','citation_numbers_valid':True}
