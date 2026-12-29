"""Read-only evidence orchestration; structured links are never inferred from names."""
import re
import psycopg
from psycopg import sql
from .data import settings, safe_source_url
from .corpus import clean_narrative


def area_evidence(question, limit=5):
    """Find literal protected area names and their explicitly linked records."""
    dsn, schema = settings()
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        reserves = conn.execute(sql.SQL("SELECT source_id,name,detail_url,description,conservation_criteria FROM {}.nature_reserves WHERE length(trim(name))>=5 AND strpos(lower(%s),lower(trim(name)))>0 ORDER BY length(name) DESC,source_id LIMIT %s").format(sql.Identifier(schema)), (question, limit+1)).fetchall()
        parks = conn.execute(sql.SQL("SELECT park_id,title,detail_url,da_dang_sinh_hoc,he_thuc_vat,he_dong_vat FROM {}.national_parks_vn WHERE length(trim(title))>=5 AND strpos(lower(%s),lower(trim(title)))>0 ORDER BY length(title) DESC,park_id LIMIT %s").format(sql.Identifier(schema)), (question, limit+1)).fetchall()
        matches=[]
        for table,rows in (('nature_reserves',reserves),('national_parks_vn',parks)):
            for pk,name,url,*fields in rows[:limit]:
                if not re.search(r'(?<!\w)'+re.escape(name.strip())+r'(?!\w)',question,re.I):continue
                matches.append({'table':table,'id':str(pk),'name':name,'source_url':safe_source_url(url),'fields':fields})
        if not matches:return {'matches':[],'documents':[],'truncated':len(reserves)>limit or len(parks)>limit}
        longest=max(len(x['name']) for x in matches)
        matches=[x for x in matches if len(x['name'])==longest]
        docs=[]; truncated=len(reserves)>limit or len(parks)>limit
        for a in matches:
            for i,value in enumerate(a.pop('fields')):
                text=clean_narrative(value)
                if text:docs.append({'document_id':f"{a['table']}:{a['id']}:field:{i}",'source_name':a['table'],'source_url':a['source_url'],'content':text,'group':'area'})
            if a['table']=='national_parks_vn':
                images=conn.execute(sql.SQL('SELECT image_id,caption,source_image_url FROM {}.national_park_images WHERE park_id=%s AND source_image_url IS NOT NULL ORDER BY image_order LIMIT 11').format(sql.Identifier(schema)),(a['id'],)).fetchall()
                if len(images)>10:truncated=True
                for image_id,caption,image_url in images[:10]:
                    docs.append({'document_id':f'national_park_images:{image_id}','entity_id':f"national_parks_vn:{a['id']}",'source_name':'national_park_images','source_url':safe_source_url(image_url),'content':f"Ảnh của {a['name']}: {clean_narrative(caption or '')}",'group':'area'})
                continue
            queries=(
                ('ecosystems', 'SELECT ecosystem_id,inventory_name,ecosystem_type,inventory_period,description,source_citation FROM {}.nature_reserve_ecosystems WHERE reserve_source_id=%s ORDER BY ecosystem_id LIMIT 10'),
                ('inventories', 'SELECT inventory_id,inventory_name,inventory_period,species_count,publication_source FROM {}.nature_reserve_species_inventories WHERE reserve_source_id=%s ORDER BY inventory_id LIMIT 10'),
                ('genetic_resources', 'SELECT genetic_resource_id,resource_name,scientific_name,resource_classification,source_citation FROM {}.nature_reserve_genetic_resources WHERE reserve_source_id=%s ORDER BY genetic_resource_id LIMIT 10'),
                ('documents', 'SELECT document_id,title,document_type,issued_year,file_url FROM {}.nature_reserve_documents WHERE reserve_source_id=%s ORDER BY document_id LIMIT 10'),
                ('files', 'SELECT file_id,file_name,mime_type,data_group,source_url FROM {}.nature_reserve_files WHERE reserve_source_id=%s ORDER BY file_id LIMIT 10'),
            )
            for group,query in queries:
                rows=conn.execute(sql.SQL(query.replace('LIMIT 10','LIMIT 11')).format(sql.Identifier(schema)),(a['id'],)).fetchall()
                if len(rows)>10:truncated=True
                for row in rows[:10]:
                    values=[clean_narrative(str(v)) for v in row[1:] if v is not None]
                    content='; '.join(v for v in values if v)
                    if content:docs.append({'document_id':f"{group}:{row[0]}",'entity_id':f"nature_reserves:{a['id']}",'source_name':group,'source_url':safe_source_url(row[-1]) if group in {'documents','files'} else a['source_url'],'content':f"Khu bảo tồn {a['name']}; {group}: {content}",'group':'area'})
    return {'matches':matches,'documents':docs,'truncated':truncated}


def evidence_bundle(question, *, region_key=None, start=None, end=None, source_table=None,
                    species_id=None, api_source=None, api_name=None):
    """Gather evidence with provenance; external lookup is explicit and supplemental."""
    from . import retrieval, rag, sources
    from .provider_evidence import (normal,has_name,provider_documents,deduplicate,gbif_taxon_document,
                                    inaturalist_taxon_document)
    if any((start,end)) and not all((start,end)):raise ValueError('Cần cả ngày bắt đầu và ngày kết thúc')
    if region_key and not all((start,end)):raise ValueError('Cần khoảng thời gian khi chọn vùng GEE')
    if bool(source_table)!=bool(species_id):raise ValueError('Cần source_table và species_id cùng nhau')
    if bool(api_source)!=bool(api_name):raise ValueError('Cần api_source và api_name cùng nhau')
    identity=retrieval.resolve_species(question)
    if source_table:
        chosen=[r for r in identity['matches'] if r['table']==source_table and r['species_id']==species_id]
        if not chosen and identity['status']=='not_found':
            selected=retrieval.species_evidence(source_table,species_id)
            if selected.get('status')=='found':
                chosen=[{'table':source_table,'species_id':species_id,'scientific_name':selected.get('scientific_name'),'common_name':selected.get('common_name')}]
        if len(chosen)!=1:raise ValueError('Loài chọn không thuộc các ứng viên của câu hỏi')
        identity={'status':'resolved','matches':chosen,'truncated':False}
    if identity['status']=='ambiguous':return {'status':'ambiguous_species','identity':identity,'documents':[],'database_read_only':True}
    area=area_evidence(question); docs=[]; species=None; occurrences=None; links=None; warnings=[]
    if len(area['matches'])>1:warnings.append('Tên khu vực có nhiều hồ sơ; chưa tự hợp nhất.')
    if area.get('truncated'):warnings.append('Dữ liệu liên quan khu vực bị giới hạn, còn bản ghi chưa hiển thị.')
    if identity['status']=='resolved':
        item=identity['matches'][0]; species=retrieval.species_evidence(item['table'],item['species_id'])
        name=item.get('scientific_name') or item.get('common_name') or item['species_id']
        if species.get('status')=='found':
            name=species.get('scientific_name') or species.get('common_name') or species['id']
            docs.append({'document_id':species['id']+':identity','content':f"Tên Việt Nam: {species.get('common_name')}; tên khoa học: {species.get('scientific_name')}.",'source_name':item['table'],'source_url':None,'group':'species'})
            for v in species['evidence']:
                docs.append({'document_id':species['id']+':'+v['field'],'content':v['content'],'source_name':v['source_table'],'source_url':v['source_url'],'group':'species'})
            for i,v in enumerate(species['vn_redlist_matches']):
                if not v.get('category'):continue
                details=[]
                if v['criteria']:details.append(f"tiêu chí {v['criteria']}")
                if v['published_year']:details.append(f"năm {v['published_year']}")
                qualifiers=', '+', '.join(details) if details else ''
                docs.append({'document_id':species['id']+f':redlist:{i}',
                             'content':f"Hồ sơ {v['scientific_name']} trong Sách đỏ Việt Nam ghi phân hạng {v['category']}{qualifiers}.",
                             'title':'Sách đỏ Việt Nam','source_field':'redlist_category',
                             'source_name':'vnredlist_profiles','source_url':v['source_url'],'group':'conservation',
                             'match_method':v['match_method'],'confidence':v['confidence']})
            for i,v in enumerate(species['conservation_labels']):
                docs.append({'document_id':species['id']+f':conservation:{i}', 'content':f"{name}: thuật ngữ bảo tồn {v['term']}; phân hạng {v['category']}; tiêu chí {v['criteria']}; trường nguồn {v['source_field']}; văn bản khớp {v['matched_text']}.",'source_name':'species_conservation_terms','source_url':v['source_url'],'group':'conservation'})
            for i,v in enumerate(species['taxonomy']):
                docs.append({'document_id':species['id']+f':taxonomy:{i}', 'content':f"{name}: phân loại {v['rank']} {v['canonical_name']}; phương pháp đối chiếu {v['mapping_method']}.",'source_name':'species_taxonomy','source_url':None,'group':'species'})
            docs.extend(retrieval.linked_species_documents(item['table'],item['species_id']))
        occurrences=retrieval.species_occurrences(item['table'],item['species_id'])
        links=retrieval.species_regions(item['table'],item['species_id'])
        for occ in occurrences['records'][:5]:
            docs.append({'document_id':'gbif:'+str(occ['occurrence_id']),
                         'content':f"{name}: bản ghi GBIF {occ['occurrence_id']}, ngày {occ['observed_date']}; "
                                   f"loại ghi nhận {occ['basis_of_record']}; đối chiếu {occ['match_method']}.",
                         'source_name':'GBIF','source_url':occ['source_url'],'group':'occurrence'})
        for a in links['protected_areas'][:5]:
            docs.append({'document_id':'reserve-link:'+a['id'],'content':f"{name} có quan hệ với khu bảo tồn {a['name']} thông qua bản ghi occurrence; không khẳng định hiện diện hiện tại.",'source_name':'nature_reserve_occurrence_matches','source_url':a['source_url'],'group':'area'})
    else:warnings.append('Chưa xác định được loài từ câu hỏi.')
    docs.extend(area['documents'])
    profiles=retrieval.redlist_documents(question)
    docs.extend(profiles['documents'])
    if profiles.get('truncated'):warnings.append('Danh sách hồ sơ Sách đỏ bị giới hạn.')
    entity_id=('species:'+species['id']) if species and species.get('status')=='found' else None
    result=rag.search(question,limit=10,entity_id=entity_id) if entity_id else {'evidence':[],'strategy':'structured_only'}
    if entity_id and not result['evidence'] and species.get('scientific_name'):
        result=rag.search(species['scientific_name'],limit=10,entity_id=entity_id)
    articles=[]
    if sources.wants_literature(question):
        from .literature import explicit_doi, requested_kind
        preference=requested_kind(question)
        if explicit_doi(question):
            articles=rag.search(question,limit=8,entity_id=entity_id,source_names=rag.LITERATURE_SOURCES,
                                literature_kind=preference)['evidence']
        elif entity_id and species.get('scientific_name'):
            name=species['scientific_name']
            articles=rag.search(name,limit=8,entity_id=entity_id,source_names=rag.LITERATURE_SOURCES,
                                literature_kind=preference)['evidence']
            if not articles:
                articles=rag.search(name,limit=8,source_names=rag.LITERATURE_SOURCES,
                                    literature_kind=preference)['evidence']
    for r in [*result['evidence'],*articles]:
        if species and r.get('source_name') in rag.LITERATURE_SOURCES and not (
            r.get('section') in ('metadata','abstract','open_fulltext') and r.get('entity_id')==entity_id
            or has_name(r.get('title'),species.get('scientific_name')) or has_name(r.get('content'),species.get('scientific_name'))
        ):
            warnings.append('Bỏ tài liệu trong index không có bằng chứng nhắc tên khoa học loài đã chọn.')
            continue
        docs.append({**r,'group':'literature'})
    env=[]
    regions=[region_key] if region_key else (links['gee_regions'][:3] if links and start and end else [])
    if region_key:
        if not links or region_key not in links['gee_regions']:
            warnings.append('Vùng GEE do người dùng chọn; chưa xác nhận vùng có liên kết với loài hoặc khu bảo tồn được hỏi.')
        else:warnings.append('Vùng GEE liên kết qua occurrence; thời điểm ghi nhận và kỳ môi trường có thể khác nhau.')
    elif regions:
        warnings.append('Vùng GEE liên kết qua occurrence; thời điểm ghi nhận và kỳ môi trường có thể khác nhau.')
    if links and len(links['gee_regions'])>3 and not region_key:warnings.append('Chỉ truy vấn tối đa 3 vùng GEE liên kết; còn vùng chưa hiển thị.')
    if start and end and not regions:warnings.append('Không có vùng GEE được chọn hoặc liên kết với loài.')
    for region in regions:
        records=rag.environment(region,start,end)
        if not region_key and region not in links.get('anchor_regions', []):
            records['records']=[r for r in records['records'] if r['availability']!='available_point_sample']
        env.append(records)
        if not records['records']:warnings.append(f'Không có dữ liệu GEE trong khoảng chọn cho vùng {region}, hoặc vùng không thuộc biên giới VN đã lưu.')
        if records.get('truncated'):warnings.append(f'Dữ liệu GEE vùng {region} đã bị giới hạn; còn bản ghi chưa hiển thị.')
        for r in records['records']:
            text=(f"Vùng {region}; {r['variable']}: {r['value']} {r['unit']}; trạng thái {r['availability']}; lý do thiếu {r['missing_reason']}; "
                  f"phạm vi {r['spatial_support']}; kỳ {r['period_start']}–{r['period_end']}; dữ liệu tĩnh {r['static_reference']}; "
                  f"giai đoạn tham chiếu {r.get('reference_start')}–{r.get('reference_end')}; độ phân giải {r.get('scale_m')} m.")
            docs.append({'document_id':str(r['run_id'])+':'+str(r['evidence_id']),'content':text,'source_name':r['source_id'],'source_url':r['catalog_url'],'group':'environment',
                         'run_id':str(r['run_id']),'evidence_id':str(r['evidence_id']),'variable':r['variable'],'region_key':region})
    external=None; external_responses=[]
    if api_source:
        if not entity_id or normal(api_name)!=normal(species.get('scientific_name')):
            raise ValueError('Chỉ gắn API khi tên tra cứu trùng tên khoa học của loài đã xác định')
        selected=list(dict.fromkeys(part.strip() for part in api_source.split(',') if part.strip()))
        if not selected or any(part not in sources.SOURCES for part in selected):raise ValueError('Nguồn API không hợp lệ')
        for provider in selected:
            try:response=sources.lookup(provider,api_name)
            except Exception as exc:
                response={'source':provider,'status':'failed','error_type':type(exc).__name__}
                if provider=='iucn':
                    import os
                    if not os.getenv('IUCN_API_TOKEN'):response['reason']='IUCN_API_TOKEN is not configured'
            external_responses.append(response)
            if response.get('data') and provider in {'europepmc','crossref','iucn'}:
                docs.extend(provider_documents(provider,api_name,response,entity_id))
            if response.get('data') and provider=='gbif':
                document=gbif_taxon_document(api_name,response['data'],entity_id)
                if document:
                    docs.append(document)
            elif response.get('data') and provider=='inaturalist':
                for taxon in response['data'].get('results',[])[:3]:
                    document=inaturalist_taxon_document(api_name,taxon,entity_id)
                    if document:
                        docs.append(document)
    # Interleave groups so long species descriptions do not automatically crowd out GEE.
    for doc in docs:
        if entity_id and doc.get('group') in {'species','occurrence','conservation'}:doc.setdefault('entity_id',entity_id)
    docs=deduplicate(docs)
    if external_responses:
        summaries=[]
        for response in external_responses:
            provider=response['source'];label={'iucn':'IUCN Red List','gbif':'GBIF API','inaturalist':'iNaturalist API'}.get(provider,provider)
            if 'data' not in response:summaries.append(response);continue
            summaries.append({'source':provider,'status':'completed','request_url':response.get('request_url'),
                              'matched_evidence':sum(1 for d in docs if any(p.get('source_name')==label for p in d.get('provenance',[])))})
        external=summaries[0] if len(summaries)==1 else summaries
    buckets={}
    for doc in docs:buckets.setdefault(doc['group'],[]).append(doc)
    ordered=[]
    while any(buckets.values()):
        for group in ('species','environment','conservation','occurrence','area','literature','external'):
            if buckets.get(group):ordered.append(buckets[group].pop(0))
    return {'status':'evidence_ready' if ordered else 'no_evidence','identity':identity,'species':species,
            'occurrences':occurrences,'linked_regions':links,'areas':area['matches'],'environment':env,
            'documents':ordered,'retrieval_strategy':result['strategy'],'external_lookup':external,
            'warnings':warnings,'database_read_only':True,
            'limitations':['Occurrence is not population size or proof of current presence; environmental context is not climate preference.',
                           'Matching a scientific name in literature establishes a mention, not proof of a biological claim or presence in Vietnam.',
                           'Taxonomic synonyms, older IUCN assessments and geographic scopes require expert verification.']}
