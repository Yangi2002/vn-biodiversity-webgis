"""Read named Vietnamese areas against the WebGIS boundary snapshot and GBIF data."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import unicodedata

import psycopg
from psycopg import sql

from .data import safe_source_url, settings


def normalize(text):
    decomposed=unicodedata.normalize('NFD',text.casefold().replace('đ','d'))
    return ' '.join(''.join(c for c in decomposed if unicodedata.category(c)!='Mn').split())


def provinces_path():
    if os.getenv('STAC_PROVINCES_FILE'):
        return Path(os.environ['STAC_PROVINCES_FILE'])
    project=Path(__file__).resolve().parents[2]
    packaged=project/'data/vietnam-provinces.geojson'
    return packaged if packaged.is_file() else project.parent/'vn-biodiversity-webgis-UI/public/geo/vietnam-provinces.geojson'


@lru_cache(maxsize=2)
def province_catalog(path):
    if not path.is_file():
        return ()
    features=json.loads(path.read_text(encoding='utf-8-sig'))['features']
    result=[]
    for feature in features:
        props,geom=feature['properties'],feature['geometry']
        if not props.get('id') or not props.get('name') or geom.get('type') not in ('Polygon','MultiPolygon'):
            continue
        polygons=geom['coordinates'] if geom['type']=='MultiPolygon' else [geom['coordinates']]
        coords=[point for polygon in polygons for ring in polygon for point in ring]
        xs,ys=zip(*[point[:2] for point in coords])
        result.append({'kind':'province','key':props['id'],'name':props['name'],
                       'label':'tỉnh/thành '+props['name'],'reference':props['name'],
                       'source_url':safe_source_url(props.get('source')),
                       'geometry':json.dumps(geom,separators=(',',':')),
                       'bounds':(min(xs),max(xs),min(ys),max(ys))})
    return tuple(result)


_WARD=re.compile(r'(?<!thị )\b(xã|phường|thị\s+trấn)\s+([^,;?.!]+)',re.I)
_WARD_TAIL=re.compile(r'\s+(?:thuộc|tại|nằm|trong|ở|tỉnh|huyện|có|nào|ra sao|như thế nào|về môi trường|về đa dạng)\b',re.I)
_PLACE_PREFIX=r'(?:tại|ở|về|quanh|thuộc|của|vùng|tỉnh|thành phố|khu vực|địa bàn|môi trường|khí hậu|sinh thái|đa dạng sinh học)'


def resolve_place(question):
    catalog=province_catalog(provinces_path())
    normalized=normalize(question).strip('?.!,; ')
    provinces=[item for item in catalog if normalized==normalize(item['name'])
               or re.match(rf'^{re.escape(normalize(item["name"]))}\s+(?:co|gom|thuoc|nhu|ra sao)\b',normalized) or re.search(
        rf'\b{normalize(_PLACE_PREFIX)}\s+(?:tinh\s+|thanh pho\s+)?{re.escape(normalize(item["name"]))}(?!\w)',normalized)]
    province=max(provinces,key=lambda item:len(item['name']),default=None)
    ward=_WARD.search(question)
    if not ward:
        return province
    name=_WARD_TAIL.split(ward[2].strip(),maxsplit=1)[0].strip()
    if not name or normalize(name) in ('nay','do','nao','thi sao'):
        return province
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=5,options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout='12s'")
        records=conn.execute(sql.SQL('''
            SELECT DISTINCT source_payload::jsonb #>> '{{gadm,level3,gid}}',
                source_payload::jsonb #>> '{{gadm,level3,name}}',
                source_payload::jsonb #>> '{{gadm,level2,name}}',
                source_payload::jsonb #>> '{{gadm,level1,name}}'
            FROM {}.gbif_occurrences
            WHERE source_payload::jsonb->>'countryCode'='VN'
              AND lower(trim(source_payload::jsonb #>> '{{gadm,level3,name}}'))=lower(trim(%s))
              AND (%s::text IS NULL OR lower(source_payload::jsonb #>> '{{gadm,level1,name}}')=lower(%s))
            LIMIT 15
        ''').format(sql.Identifier(schema)),(name,province['name'] if province else None,province['name'] if province else None)).fetchall()
    records=[row for row in records if row[0]]
    if len(records)!=1:
        return {'kind':'unresolved_ward','name':name,'label':f'{ward[1]} {name}',
                'candidates':[', '.join(part for part in row[1:] if part) for row in records]}
    key,name,district,province_name=records[0]
    label=', '.join(part for part in (f'{ward[1].lower()} {name}',district,province_name) if part)
    return {'kind':'ward','key':key,'name':name,'label':label,
            'reference':f'{ward[1].lower()} {name}, tỉnh {province_name}'}


def place_occurrences(place, start=None, end=None, species=None):
    """Summarize filtered records by GBIF species key without returning coordinates."""
    dsn,schema=settings()
    ident=sql.Identifier(schema)
    if place['kind']=='province':
        minx,maxx,miny,maxy=place['bounds']
        scope=sql.SQL('''o.longitude BETWEEN %s AND %s AND o.latitude BETWEEN %s AND %s
            AND ST_Covers(boundary.geom,ST_SetSRID(ST_MakePoint(o.longitude,o.latitude),4326))''')
        inputs=(minx,maxx,miny,maxy)
        geometry=place['geometry']
    else:
        scope=sql.SQL("o.source_payload::jsonb #>> '{gadm,level3,gid}'=%s")
        inputs=(place['key'],)
        geometry=None
    species_part=sql.SQL('')
    species_args=()
    if species:
        table,key=species['id'].split(':',1)
        species_part=sql.SQL('''AND EXISTS (SELECT 1 FROM {}.species_gbif_occurrence_matches m
            WHERE m.gbif_occurrence_key=o.gbif_occurrence_key AND m.source_table=%s AND m.species_id=%s)''').format(ident)
        species_args=(table,key)
    statement=sql.SQL('''
        WITH boundary AS (SELECT ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s::text),4326)) AS geom),
        scoped AS MATERIALIZED (
            SELECT o.gbif_occurrence_key, o.observed_date, o.source_payload::jsonb->>'speciesKey' AS species_key,
                o.source_payload::jsonb->>'species' AS scientific
            FROM {schema}.gbif_occurrences o CROSS JOIN boundary
            WHERE o.source_payload::jsonb->>'countryCode'='VN'
              AND o.latitude IS NOT NULL AND o.longitude IS NOT NULL AND NOT coalesce(o.has_geospatial_issue,false)
              AND ({scope})
              AND (%s::text IS NULL OR (o.observed_date ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}($|T| )'
                   AND left(o.observed_date,10)>=%s::text AND left(o.observed_date,10)<%s::text))
              {species_part}
        ), ranked AS (
            SELECT species_key,min(scientific) AS name,count(*) AS records
            FROM scoped WHERE species_key ~ '^[0-9]+$' AND nullif(trim(scientific),'') IS NOT NULL
            GROUP BY species_key ORDER BY records DESC, species_key LIMIT 8
        ), matching_regions AS (
            SELECT g.region_key FROM {schema}.gee_region_occurrences g JOIN scoped s USING(gbif_occurrence_key)
            UNION
            SELECT r.region_key FROM {schema}.gee_regions r CROSS JOIN boundary
            WHERE %s AND boundary.geom IS NOT NULL AND ST_Intersects(r.aoi_geom,boundary.geom)
        ), samples AS (
            SELECT r.region_key FROM matching_regions m JOIN {schema}.gee_regions r USING(region_key)
            JOIN {schema}.gee_boundaries b USING(boundary_sha256) WHERE b.country_code='VN' ORDER BY r.region_key LIMIT 24
        )
        SELECT count(*), count(DISTINCT species_key) FILTER (WHERE species_key ~ '^[0-9]+$' AND nullif(trim(scientific),'') IS NOT NULL),
            min(left(observed_date,4)) FILTER (WHERE observed_date ~ '^[0-9]{{4}}'),
            max(left(observed_date,4)) FILTER (WHERE observed_date ~ '^[0-9]{{4}}'),
            (SELECT coalesce(jsonb_agg(ranked ORDER BY records DESC,species_key),'[]'::jsonb) FROM ranked),
            (SELECT coalesce(array_agg(region_key),'{{}}') FROM samples)
        FROM scoped
    ''').format(schema=ident,scope=scope,species_part=species_part)
    with psycopg.connect(dsn,connect_timeout=5,options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout='20s'")
        return conn.execute(statement,(geometry,*inputs,start,start,end,*species_args,
                                       place['kind']=='province' and species is None)).fetchone()


def place_reply(place, start=None, end=None, species=None, *, rank=False):
    if place['kind']=='unresolved_ward':
        names='; '.join(place['candidates'])
        message=(f'Tên {place["label"]} khớp nhiều cấp xã/phường trong dữ liệu GBIF: {names}. Anh cho biết thêm tỉnh hoặc huyện.'
                 if names else f'Kho chưa có mã hoặc ranh giới kiểm chứng cho {place["label"]}. Anh có thể ghi thêm tỉnh hoặc huyện để xác định đúng địa danh.')
        return {'status':'insufficient_evidence','answer':message,'sources':[],'answer_origin':'evidence_policy',
                'finish_reason':'place_unresolved','citation_numbers_valid':True},None
    count,taxa,earliest,latest,top,regions=place_occurrences(place,start,end,species)
    method=('tọa độ nằm trong ranh tỉnh/thành theo lớp WebGIS 63 đơn vị' if place['kind']=='province'
            else 'mã cấp xã/phường GADM đính kèm trong bản ghi GBIF')
    time=f' từ {start} đến trước {end}' if start else ''
    subject=f' của {species["common_name"] or species["scientific_name"]}' if species else ''
    text=f'Tại {place["label"]}{time}, kho WebGIS có {count:,} bản ghi GBIF{subject} có tọa độ hợp lệ. [1]'
    if not species and count:
        years=f' Các bản ghi có năm quan sát trải từ {earliest} đến {latest}.' if earliest and latest else ''
        text+=f' Có {taxa:,} mã loài GBIF trong các bản ghi này.{years} [1]'
    if species and not count:
        text+=' Phần dữ liệu hiện có chưa đủ để kết luận về sự hiện diện của loài tại đây.'
    text+=f' Phạm vi được xác định theo {method}. [2]'
    sources=[
        {'number':1,'document_id':'place:gbif:'+place['key'],'title':'Bản ghi GBIF trong kho WebGIS',
         'source_name':'GBIF / PostgreSQL','source_url':'https://www.gbif.org/occurrence/search?country=VN',
         'content':f'Đếm bản ghi theo khóa occurrence và mã GBIF speciesKey trong phạm vi {place["label"]}.'},
        {'number':2,'document_id':'place:boundary:'+place['key'],'title':'Phạm vi hành chính theo dữ liệu đã lưu',
         'source_name':'WebGIS / SimpleMaps' if place['kind']=='province' else 'GBIF / GADM',
         'source_url':place.get('source_url') or 'https://www.gbif.org/occurrence/search?country=VN',
         'content':f'{place["label"]}, {method}.'},
    ]
    if rank and top:
        lines=[]
        for item in top:
            key=item['species_key']
            if not re.fullmatch(r'\d+',key):
                continue
            number=len(sources)+1
            sources.append({'number':number,'document_id':'gbif:taxon:'+key,'title':item['name'],
                            'source_name':'GBIF','source_url':'https://www.gbif.org/species/'+key})
            lines.append(f'• {item["name"]} · {item["records"]:,} bản ghi [{number}]')
        text+='\n\nCác loài có nhiều bản ghi nhất trong kho:\n'+'\n'.join(lines)
        text+='\n\nTần suất ghi nhận còn phụ thuộc vào thời gian, địa điểm và công sức khảo sát.'
    context={'label':place['label'],'reference':place['reference'],'record_count':count,'species_count':taxa,
             'gee_regions':regions,'start':start,'end':end,'method':method}
    return {'status':'generated','answer':text,'sources':sources,'answer_origin':'database_query',
            'finish_reason':'place_occurrences','citation_numbers_valid':True,'place_context':context},context


def answer_in_place(place, question, bundle, start, end):
    from .assistant_context import environmental_context, measurement_evidence, mentions_gee
    from .respond import habitat_sources
    from .sources import wants_literature

    species=bundle.get('species')
    rank=not species and bool(re.search(r'thông tin|tổng quan|phổ biến|nhiều nhất|loài nào|top\s+\d|danh sách loài|các loài',question,re.I))
    reply,scope=place_reply(place,start,end,species,rank=rank)
    if scope is None:
        return reply
    if wants_literature(question):
        from .provider_evidence import has_name
        from .rag import LITERATURE_SOURCES, search
        articles=[doc for doc in bundle['documents'] if doc.get('source_name') in LITERATURE_SOURCES]
        if not species:
            articles=search(place['name'],limit=8,source_names=LITERATURE_SOURCES)['evidence']
        matched=[{**doc,'content':doc.get('title') or doc['content']} for doc in articles
                 if has_name(doc.get('title'),place['name']) or has_name(doc.get('content'),place['name'])]
        if matched:
            add_cited_section(reply,matched[:4],heading='Tài liệu trong kho có nhắc đến địa danh')
        else:
            reply['answer']+='\n\nChỉ mục bài báo hiện chưa có tài liệu khớp với địa danh được hỏi.'
    environment,metrics=environmental_context(question,bundle,start,end,place_scope=scope)
    if environment:
        if species:
            habitat=habitat_sources(bundle)
            if habitat:
                add_cited_section(reply,habitat[:1],heading='Điều kiện sống theo hồ sơ loài')
        show_engine = mentions_gee(question)
        add_cited_section(reply, measurement_evidence(metrics, 'area', show_engine=show_engine),
                          heading='Số liệu môi trường tại các vùng đo' + (' GEE' if show_engine else ''))
        reply['answer']+='\n\n'+environment['message']
        reply.update(environmental_context=environment,environmental_metrics=metrics)
    return reply


def add_cited_section(reply,documents,*,heading):
    if not documents:
        return
    lines=[]
    for doc in documents:
        number=len(reply['sources'])+1
        content=doc['content'].strip()
        lines.append(f'{content} [{number}]')
        reply['sources'].append({**doc,'number':number})
    reply['answer']+='\n\n'+(heading+'\n' if heading else '')+'\n\n'.join(lines)
