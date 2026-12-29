"""Narrow, read-only initial access to species records and provenance."""
from psycopg import sql
import psycopg
from .data import settings,safe_source_url

SPECIES_TABLES=('animal_db_vn','plant_db_vn','insect_db_vn','fungi_db_vn','algae_db_vn','protista_db_vn')
NARRATIVE_FIELDS=('dac_diem_nhan_dang','sinh_hoc_sinh_thai','phan_bo','phan_hang','tinh_trang','bien_phap_bao_ve')


def redlist_documents(question,limit=5):
    """Match literal taxon names and expose only labeled scientific profile fields."""
    import re
    from .corpus import clean_narrative
    if not isinstance(question,str) or not question.strip() or len(question)>2000:raise ValueError('Invalid question')
    dsn,schema=settings()
    fields=('distribution_vietnam','biological_ecology','habitat','threats','conservation_status','protection_measures')
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION READ ONLY');conn.execute("SET LOCAL statement_timeout='15s'")
        stmt=sql.SQL("SELECT profile_id,scientific_name,vietnamese_name,redlist_category,redlist_criteria,published_year,page_url,assessor,contributors,{} FROM {}.vnredlist_profiles WHERE (length(trim(scientific_name))>=6 AND strpos(lower(%s),lower(trim(scientific_name)))>0) OR (length(trim(vietnamese_name))>=5 AND strpos(lower(%s),lower(trim(vietnamese_name)))>0) ORDER BY length(scientific_name) DESC,profile_id LIMIT %s").format(sql.SQL(',').join(map(sql.Identifier,fields)),sql.Identifier(schema))
        found=conn.execute(stmt,(question,question,limit+1)).fetchall()
    matched=[]
    for row in found:
        names=[n for n in row[1:3] if isinstance(n,str) and n.strip() and re.search(r'(?<!\w)'+re.escape(n.strip())+r'(?!\w)',question,re.I)]
        if names:matched.append((max(map(len,names)),row))
    if not matched:return {'documents':[],'truncated':len(found)>limit,'matches':[]}
    longest=max(n for n,_ in matched);matched=[r for n,r in matched if n==longest][:limit]
    docs=[];matches=[]
    for pk,scientific,vn,category,criteria,year,url,assessor,contributors,*values in matched:
        entity=f'vnredlist_profiles:{pk}';matches.append({'entity_id':entity,'scientific_name':scientific,'name':vn})
        metadata={'entity_id':entity,'source_entity_id':entity,'source_name':'vnredlist_profiles','source_url':safe_source_url(url),
                  'profile_id':str(pk),'scientific_name':scientific,'published_year':year,'source_assessor':assessor,'source_contributors':contributors,'group':'conservation'}
        if category:
            docs.append({**metadata,'document_id':entity+':redlist_category','source_field':'redlist_category','category':category,
                         'content':f'Hồ sơ {scientific}: phân hạng {category}, tiêu chí {criteria}, năm {year}; nguồn Sách đỏ Việt Nam.'})
        for field,value in zip(fields,values):
            content=clean_narrative(value)
            if content:docs.append({**metadata,'document_id':entity+':'+field,'source_field':field,'content':content})
    return {'documents':docs,'matches':matches,'truncated':len(found)>limit}


def search_species(query,limit=10):
    if not isinstance(query,str) or not query.strip() or len(query)>200 or not 1<=limit<=50:
        raise ValueError('Invalid species query or limit')
    dsn,schema=settings()
    output=[]
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='10s'")
        for table in SPECIES_TABLES:
            url_column=sql.SQL('NULL::text') if table in {'algae_db_vn','protista_db_vn'} else sql.Identifier('detail_url')
            stmt=sql.SQL('SELECT species_id, ten_viet_nam, ten_latin, {} FROM {}.{} WHERE lower(ten_viet_nam)=lower(%s) OR lower(ten_latin)=lower(%s) ORDER BY species_id LIMIT %s').format(url_column,sql.Identifier(schema),sql.Identifier(table))
            for species_id,common,scientific,url in conn.execute(stmt,(query.strip(),query.strip(),limit)).fetchall():
                output.append({'id':f'{table}:{species_id}','common_name':common,'scientific_name':scientific,
                               'source_table':table,'source_url':safe_source_url(url)})
    return {'matches':output,'ambiguous':len(output)>1,'database_read_only':True}


def resolve_species(question,limit=20):
    """Find literal names in a natural question; preserve ties instead of merging."""
    if not isinstance(question,str) or not question.strip() or len(question)>1000 or not 1<=limit<=50:
        raise ValueError('Invalid question or limit')
    import re
    dsn,schema=settings(); matches=[]; incomplete=False
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='10s'")
        for table in SPECIES_TABLES:
            query=sql.SQL("SELECT species_id,ten_viet_nam,ten_latin FROM {}.{} WHERE (length(trim(ten_viet_nam))>=4 AND strpos(lower(%s),lower(trim(ten_viet_nam)))>0) OR (length(trim(ten_latin))>=6 AND strpos(lower(%s),lower(trim(ten_latin)))>0) ORDER BY species_id LIMIT %s").format(sql.Identifier(schema),sql.Identifier(table))
            found=conn.execute(query,(question,question,limit+1)).fetchall()
            if len(found)>limit:incomplete=True
            for pk,vn,latin in found[:limit]:
                lengths=[len(n.strip()) for n in (vn,latin) if isinstance(n,str) and n.strip() and re.search(r'(?<!\w)'+re.escape(n.strip())+r'(?!\w)',question,re.I)]
                if lengths:matches.append({'table':table,'species_id':str(pk),'common_name':vn,'scientific_name':latin,'matched_length':max(lengths)})
    if not matches:return {'status':'ambiguous' if incomplete else 'not_found','matches':[],'truncated':incomplete}
    longest=max(x['matched_length'] for x in matches);chosen=[x for x in matches if x['matched_length']==longest]
    if incomplete or len(chosen)>limit:return {'status':'ambiguous','matches':chosen[:limit],'truncated':True}
    return {'status':'resolved' if len(chosen)==1 else 'ambiguous','matches':chosen,'truncated':False}


def species_evidence(table,species_id):
    """Return explicit database facts and labels with their source fields."""
    if table not in SPECIES_TABLES or not isinstance(species_id,str) or not species_id or len(species_id)>100:
        raise ValueError('Invalid species reference')
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='10s'")
        url=sql.SQL('NULL::text') if table in {'algae_db_vn','protista_db_vn'} else sql.Identifier('detail_url')
        fields=NARRATIVE_FIELDS+('gia_tri','mo_ta','mo_ta_loai','dac_diem_bo_sung','kich_thuoc','tai_lieu_dan')
        if table in {'plant_db_vn','fungi_db_vn','algae_db_vn','protista_db_vn'}:fields+=('cong_dung',)
        stmt=sql.SQL('SELECT ten_viet_nam,ten_latin,{},{} FROM {}.{} WHERE species_id=%s').format(url,sql.SQL(',').join(map(sql.Identifier,fields)),sql.Identifier(schema),sql.Identifier(table))
        row=conn.execute(stmt,(species_id,)).fetchone()
        if row is None:return {'status':'not_found','database_read_only':True}
        common,scientific,url,*values=row
        taxonomy=conn.execute(sql.SQL('SELECT t.taxon_id,t.rank,t.canonical_name,s.mapping_method FROM {}.species_taxonomy s JOIN {}.taxa t ON s.taxon_id=t.taxon_id WHERE s.source_table=%s AND s.species_id=%s ORDER BY t.rank,t.canonical_name').format(sql.Identifier(schema),sql.Identifier(schema)),(table,species_id)).fetchall()
        conservation=conn.execute(sql.SQL('SELECT c.term_text,c.category_code,c.criteria_code,c.canonical_url,s.source_field,s.matched_text FROM {}.species_conservation_terms s JOIN {}.conservation_terms c ON s.term_id=c.term_id WHERE s.source_table=%s AND s.species_id=%s').format(sql.Identifier(schema),sql.Identifier(schema)),(table,species_id)).fetchall()
        redlist=conn.execute(sql.SQL('SELECT p.scientific_name,p.vietnamese_name,p.redlist_category,p.redlist_criteria,p.published_year,p.page_url,m.match_method,m.confidence FROM {}.species_vnredlist_matches m JOIN {}.vnredlist_profiles p ON p.profile_id=m.profile_id WHERE m.source_table=%s AND m.species_id=%s').format(sql.Identifier(schema),sql.Identifier(schema)),(table,species_id)).fetchall()
    from .corpus import clean_narrative
    evidence=[]
    from .cleaning import field_text,conservation_sources
    for field,value in zip(fields,values):
        content=field_text(clean_narrative(value),field)
        if content:evidence.append({'field':field,'content':content,'source_table':table,'source_url':safe_source_url(url)})
    labels=[{'term':term,'category':cat,'criteria':crit,'source_url':safe_source_url(link),'source_field':field,'matched_text':text} for term,cat,crit,link,field,text in conservation]
    valid_labels,rejected_labels=conservation_sources(labels,evidence,redlist)
    return {'status':'found','id':f'{table}:{species_id}','common_name':common,'scientific_name':scientific,
            'source_url':safe_source_url(url),
            'evidence':evidence,
            'taxonomy':[{'taxon_id':str(i),'rank':rank,'canonical_name':name,'mapping_method':method} for i,rank,name,method in taxonomy],
            'conservation_labels':valid_labels,'rejected_conservation_labels':rejected_labels,
            'vn_redlist_matches':[{'scientific_name':name,'vietnamese_name':vn,'category':category,'criteria':criteria,'published_year':year,'source_url':safe_source_url(link),'match_method':method,'confidence':str(confidence) if confidence is not None else None} for name,vn,category,criteria,year,link,method,confidence in redlist],
            'database_read_only':True}


def species_occurrences(table,species_id,limit=100):
    """Vietnam-labeled occurrence sample; records are not individual counts."""
    if table not in SPECIES_TABLES or not isinstance(species_id,str) or not species_id or not 1<=limit<=500:
        raise ValueError('Invalid species reference or limit')
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        stmt=sql.SQL("SELECT o.gbif_occurrence_key,o.latitude,o.longitude,o.observed_date,o.basis_of_record,o.occurrence_url,m.match_method FROM {}.species_gbif_occurrence_matches m JOIN {}.gbif_occurrences o ON o.gbif_occurrence_key=m.gbif_occurrence_key WHERE m.source_table=%s AND m.species_id=%s AND upper(o.source_payload::jsonb->>'countryCode')='VN' ORDER BY o.observed_date DESC NULLS LAST,o.gbif_occurrence_key LIMIT %s").format(sql.Identifier(schema),sql.Identifier(schema))
        rows=conn.execute(stmt,(table,species_id,limit+1)).fetchall()
    names=('occurrence_id','latitude','longitude','observed_date','basis_of_record','source_url','match_method')
    records=[dict(zip(names,row)) for row in rows[:limit]]
    for record in records:record['source_url']=safe_source_url(record['source_url'])
    return {'records':records,'truncated':len(rows)>limit,
            'country_filter':'GBIF source countryCode=VN; unknown country excluded',
            'interpretation':'Occurrence records are not counts of individual organisms', 'database_read_only':True}


def linked_species_documents(table,species_id):
    """Additional approved scientific tables with an explicit species relation."""
    if table not in SPECIES_TABLES or not isinstance(species_id,str) or not species_id:raise ValueError('Invalid species')
    from .corpus import clean_narrative
    dsn,schema=settings();docs=[];entity=f'species:{table}:{species_id}'
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        queries=(
            ('keywords',"SELECT k.keyword_id,k.keyword_text,k.description_text,k.keyword_url FROM {}.species_keyword_links l JOIN {}.site_keywords k ON k.keyword_id=l.keyword_id WHERE l.source_table=%s AND l.species_id=%s ORDER BY k.keyword_id LIMIT 25"),
            ('gbif_taxonomy_cache',"SELECT species_id,query_name,accepted_scientific_name,match_type,confidence,status,gbif_usage_key FROM {}.gbif_taxonomy_cache WHERE source_table=%s AND species_id=%s LIMIT 1"),
            ('taxon_names',"SELECT n.taxon_name_id,n.name,n.name_type,n.language_code FROM {}.species_taxonomy s JOIN {}.taxon_names n ON n.taxon_id=s.taxon_id WHERE s.source_table=%s AND s.species_id=%s ORDER BY n.taxon_name_id LIMIT 30"),
            ('species_images',"SELECT image_id,caption,source_image_url,license,attribution FROM {}.species_images WHERE source_table=%s AND species_id=%s AND source_image_url IS NOT NULL ORDER BY image_order LIMIT 10"),
            ('showpic_metadata',"SELECT showpic_id,caption_text,source_image_url,latinname,author FROM {}.species_showpic_metadata WHERE source_table=%s AND species_id=%s AND source_image_url IS NOT NULL ORDER BY image_order LIMIT 10"),
            ('keyword_images',"SELECT i.keyword_image_id,k.keyword_text,i.source_image_url,k.keyword_url FROM {}.species_keyword_links l JOIN {}.site_keywords k ON k.keyword_id=l.keyword_id JOIN {}.site_keyword_images i ON i.keyword_id=k.keyword_id WHERE l.source_table=%s AND l.species_id=%s AND i.source_image_url IS NOT NULL ORDER BY i.keyword_image_id LIMIT 10"),
            ('taxonomy_ancestors',"SELECT t.taxon_id,t.canonical_name,t.rank,c.depth FROM {}.species_taxonomy s JOIN {}.taxon_closure c ON c.descendant_taxon_id=s.taxon_id JOIN {}.taxa t ON t.taxon_id=c.ancestor_taxon_id WHERE s.source_table=%s AND s.species_id=%s ORDER BY c.depth LIMIT 30"),
        )
        for source,query in queries:
            count=query.count('{}');stmt=sql.SQL(query).format(*[sql.Identifier(schema)]*count)
            for row in conn.execute(stmt,(table,species_id)).fetchall():
                url=safe_source_url(row[3] if source=='keywords' else row[2] if source in {'species_images','showpic_metadata','keyword_images'} else None)
                if source=='gbif_taxonomy_cache' and isinstance(row[-1],int):url=f'https://www.gbif.org/species/{row[-1]}'
                values=[clean_narrative(str(v)) for v in row[1:] if v is not None]
                content='; '.join(v for v in values if v)
                if content:docs.append({'document_id':f'{source}:{row[0]}','entity_id':entity,'source_name':source,'source_url':url,'content':f'Hồ sơ {entity}; {source}: {content}','group':'species'})
    return docs


def species_regions(table,species_id,limit=100):
    """Find protected-area links and GEE footprints covering verified occurrence points."""
    from .gee_spatial import occurrence_coverage

    if table not in SPECIES_TABLES or not isinstance(species_id,str) or not species_id or not 1<=limit<=500:
        raise ValueError('Invalid species reference or limit')
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        coverage=occurrence_coverage(conn,schema,table,species_id)
        areas=conn.execute(sql.SQL("SELECT DISTINCT a.source_id,a.name,a.detail_url FROM {}.species_gbif_occurrence_matches m JOIN {}.gbif_occurrences o ON o.gbif_occurrence_key=m.gbif_occurrence_key JOIN {}.nature_reserve_occurrence_matches r ON r.gbif_occurrence_key=m.gbif_occurrence_key JOIN {}.nature_reserves a ON a.source_id=r.reserve_source_id WHERE m.source_table=%s AND m.species_id=%s AND upper(o.source_payload::jsonb->>'countryCode')='VN' ORDER BY a.source_id LIMIT %s").format(sql.Identifier(schema),sql.Identifier(schema),sql.Identifier(schema),sql.Identifier(schema)),(table,species_id,limit+1)).fetchall()
    return {'gee_regions':coverage['gee_regions'][:limit],
            'anchor_regions':coverage['anchor_regions'][:limit],
            'coordinate_count':coverage['coordinate_count'],
            'covered_count':coverage['covered_count'],
            'protected_areas':[{'id':str(i),'name':name,'source_url':safe_source_url(url)} for i,name,url in areas[:limit]],
            'truncated':len(coverage['gee_regions'])>limit or len(areas)>limit,
            'interpretation':'Relationships are occurrence-based, not proof of habitat suitability or current presence',
            'database_read_only':True}
