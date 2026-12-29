"""Re-label the entire local Vietnamese species catalog and verify its SFT splits."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote

import psycopg
from psycopg import sql

from .assistant_context import measurement_evidence, measurement_record
from .cleaning import field_text
from .corpus import clean_narrative, entity_partition
from .data import load_db_env, safe_source_url, settings
from .dataset import sha
from .grounded_sft import example, spatial_roles
from .paragraph_data import PARENT, digest
from .quality import SFTPolicy
from .retrieval import SPECIES_TABLES
from .sft_data import verify, write_jsonl
from .sft_training import generation_validation
from .train import reviewed_sft_splits, rows, select_validation

KIND = 'stac-catalog-sft-v1'
FIELDS = {
    'dac_diem_nhan_dang': 'nhận dạng',
    'sinh_hoc_sinh_thai': 'sinh cảnh',
    'phan_bo': 'phân bố',
}
VARIABLES = ('ndvi', 'relative_humidity_pct', 'air_temperature_c',
             'observed_precipitation_mm', 'soil_water_0_7cm', 'fraction_trees', 'fraction_water')
PARTITIONS = ('train', 'validation', 'test', 'postselection')
REDLIST = {'EX', 'EW', 'CR', 'EN', 'VU', 'NT', 'LC', 'DD'}


def normal(text):
    return ' '.join((text or '').casefold().split())


def load_catalog(conn, schema):
    ident = sql.Identifier(schema)
    taxa = defaultdict(set)
    for table, pk, name in conn.execute(sql.SQL("""
        SELECT s.source_table,s.species_id,t.canonical_name
        FROM {s}.species_taxonomy s JOIN {s}.taxa t USING(taxon_id)
        WHERE lower(t.rank)='species' AND t.canonical_name IS NOT NULL
    """).format(s=ident)):
        taxa[table, str(pk)].add(name.strip())
    assessments = defaultdict(list)
    for table, pk, profile, name, category, year, url in conn.execute(sql.SQL("""
        SELECT m.source_table,m.species_id,p.profile_id,p.scientific_name,p.redlist_category,p.published_year,p.page_url
        FROM {s}.species_vnredlist_matches m JOIN {s}.vnredlist_profiles p USING(profile_id)
        WHERE p.redlist_category IS NOT NULL ORDER BY p.profile_id
    """).format(s=ident)):
        if category in REDLIST and name and safe_source_url(url):
            assessments[table, str(pk)].append((str(profile), name, category, year, safe_source_url(url)))

    for table in SPECIES_TABLES:
        url = sql.SQL('NULL::text') if table in {'algae_db_vn', 'protista_db_vn'} else sql.Identifier('detail_url')
        query = sql.SQL('SELECT species_id,ten_viet_nam,ten_latin,{},{} FROM {}.{} ORDER BY species_id').format(
            url, sql.SQL(',').join(map(sql.Identifier, FIELDS)), ident, sql.Identifier(table))
        for pk, common, name, source_url, *values in conn.execute(query):
            key = table, str(pk)
            aliases = sorted(taxa[key], key=lambda value: (normal(value), value))
            common, name = clean_narrative(common), clean_narrative(name)
            accepted = [record for record in assessments[key] if normal(record[1]) in
                        {normal(name), *(normal(alias) for alias in aliases)}]
            yield {'entity_id': f'{table}:{pk}', 'group': table, 'scientific_name': name,
                   'common_name': common, 'taxon_names': aliases,
                   'scientific_group': normal(aliases[0]) if len(aliases)==1 else normal(name),
                   'source_url': safe_source_url(source_url), 'assessments': accepted,
                   'fields': {field: field_text(clean_narrative(value), field)
                              for field, value in zip(FIELDS, values, strict=True)}}


def load_geography(conn, schema):
    ident = sql.Identifier(schema)
    counts = conn.execute(sql.SQL("""
        SELECT m.source_table,m.species_id,count(DISTINCT o.gbif_occurrence_key)
        FROM {s}.species_gbif_occurrence_matches m JOIN {s}.gbif_occurrences o USING(gbif_occurrence_key)
        WHERE m.source_table=ANY(%s) AND upper(o.source_payload::jsonb->>'countryCode')='VN'
          AND NOT coalesce(o.has_geospatial_issue,false)
          AND o.latitude BETWEEN -90 AND 90 AND o.longitude BETWEEN -180 AND 180 GROUP BY 1,2
    """).format(s=ident), (list(SPECIES_TABLES),)).fetchall()
    matches = conn.execute(sql.SQL("""
        SELECT m.source_table,m.species_id,r.region_key,count(DISTINCT o.gbif_occurrence_key),
               bool_or(g.gbif_occurrence_key IS NOT NULL)
        FROM {s}.gee_regions r
        JOIN {s}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256 AND b.country_code='VN'
        JOIN {s}.gbif_occurrences o ON ST_Covers(r.aoi_geom,ST_SetSRID(ST_MakePoint(o.longitude,o.latitude),4326))
        JOIN {s}.species_gbif_occurrence_matches m ON m.gbif_occurrence_key=o.gbif_occurrence_key
        LEFT JOIN {s}.gee_region_occurrences g ON g.region_key=r.region_key
            AND g.gbif_occurrence_key=o.gbif_occurrence_key AND g.link_kind='anchor'
        WHERE m.source_table=ANY(%s) AND upper(o.source_payload::jsonb->>'countryCode')='VN'
          AND NOT coalesce(o.has_geospatial_issue,false)
          AND o.latitude BETWEEN -90 AND 90 AND o.longitude BETWEEN -180 AND 180
        GROUP BY 1,2,3 ORDER BY 1,2,3
    """).format(s=ident), (list(SPECIES_TABLES),)).fetchall()
    metrics = conn.execute(sql.SQL("""
        SELECT e.region_key,e.variable,e.value,e.unit,e.period_start,e.period_end,
               e.source_id,e.catalog_url,e.availability,e.spatial_support,e.run_id,e.evidence_id
        FROM {s}.gee_environmental_values e JOIN {s}.gee_regions r USING(region_key)
        JOIN {s}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256
        WHERE b.country_code='VN' AND e.variable=ANY(%s) AND e.static_reference IS FALSE
            AND e.period_start IS NOT NULL AND e.period_end IS NOT NULL AND e.value IS NOT NULL
            AND e.availability IN ('available','available_point_sample')
        ORDER BY period_end DESC,region_key,source_id,evidence_id
    """).format(s=ident), (list(VARIABLES),)).fetchall()
    overlap = conn.execute(sql.SQL("""
        SELECT a.region_key,b.region_key FROM {s}.gee_regions a JOIN {s}.gee_regions b
          ON a.region_key < b.region_key AND ST_DWithin(a.aoi_geom::geography,b.aoi_geom::geography,17000)
    """).format(s=ident)).fetchall()
    return counts, matches, metrics, overlap


def spatial_groups(regions, overlap, existing):
    """Keep adjacent AOIs together, including those near the width of ERA5-Land cells."""
    neighbours = defaultdict(set)
    for a,b in overlap:
        neighbours[a].add(b)
        neighbours[b].add(a)
    roles = {}
    for region in sorted(regions):
        if region in roles:
            continue
        component, pending = {region}, [region]
        while pending:
            new = neighbours[pending.pop()] - component
            component.update(new)
            pending.extend(new)
        group = 'gee-spatial:' + digest(sorted(component))
        prior = {existing[k][0] for k in component if k in existing}
        role = (None if len(prior)>1 else next(iter(prior)) if prior
                else entity_partition('gee_regions',group))
        roles.update({key:(role,group) for key in component})
    return roles


def topic_documents(record, tokenizer):
    entity = record['entity_id']
    table,pk = entity.split(':',1)
    source = record['source_url'] or f'http://localhost:4200/species/{table}/{quote(pk,safe="")}'
    name,common = record['scientific_name'],record['common_name']
    identity = f'{common} có tên khoa học là {name}.' if common else f'Hồ sơ loài ghi tên khoa học là {name}.'
    docs = [{'document_id': entity+':identity', 'content': identity, 'source_url': source,
             'source_field': 'identity', 'group': 'species',
             'identity_fields': {'scientific_name':name,'common_name':common}}]
    for field,value in record['fields'].items():
        sentence = next((s.strip() for s in re.split(r'(?<=[.!?])\s+(?=[^\d])',value)
                         if s.strip().endswith(('.', '!', '?')) and 8<=len(tokenizer.encode(s.strip()).ids)<=56
                         and not re.search(r'\b(?:quassinoid|alkaloid|điều trị|chữa bệnh|thuốc|chiết xuất)\b',s,re.I)),None)
        if sentence:
            docs.append({'document_id':entity+':'+field,'content':sentence,'source_url':source,
                         'group':'species','source_field':field,'source_content_sha256':digest(value)})
    return docs


def catalog_rows(catalog, geography, existing_roles, previous_entities, tokenizer):
    counts, matches, measured, overlap = geography
    occurrences = {f'{table}:{pk}':count for table,pk,count in counts}
    areas, by_region = defaultdict(dict),defaultdict(list)
    for table,pk,region,points,anchor in matches:
        areas[f'{table}:{pk}'][region]=(points,anchor)
    for record in measured:
        metric = measurement_record(record, 'Vùng ghi nhận')
        if metric and metric['source_url']:
            by_region[metric['region_key']].append(metric)
    roles = spatial_groups(set(by_region) | set(existing_roles), overlap, existing_roles)
    groups_seen_in_training = {r['scientific_group'] for r in catalog if r['entity_id'] in previous_entities}
    common_taxa = defaultdict(set)
    for record in catalog:
        if record['common_name']:
            common_taxa[normal(record['common_name'])].add(record['scientific_group'])
    examples, labels = [],[]
    for r in catalog:
        entity,table,name = r['entity_id'],r['group'],r['scientific_name']
        taxon = r['scientific_group']
        part = 'train' if taxon in groups_seen_in_training else entity_partition(table,entity,taxon)
        common = r['common_name']
        unambiguous_common = common and len(common_taxa[normal(common)])==1 and normal(common)!=normal(name)
        subject = common if unambiguous_common else name
        keys = ('taxon:'+taxon,)

        def add(kind, question, docs, extra=()):
            item = example(entity,part,kind,question,docs,tokenizer,source_keys=(*keys,*extra))
            if item:
                item['catalog_group']=table
                examples.append(item)

        docs = topic_documents(r,tokenizer)
        if name:
            question = (f'{subject} có tên khoa học là gì?' if unambiguous_common
                        else f'Hồ sơ {entity.split(":",1)[1]} ghi tên khoa học nào?')
            add('catalog_identity',question,docs[:1])
            if len(docs)>=3:
                add('paragraph_description',f'Giới thiệu {subject} theo hồ sơ sinh thái.',docs[:3])
            for doc in docs[1:]:
                field = doc['source_field']
                add('catalog_'+field,f'Hồ sơ ghi gì về {FIELDS[field]} của {subject}?',[doc])
            statuses = sorted(set((name,category,year,url) for _,name,category,year,url in r['assessments']),key=str)
            if len(statuses)==1:
                label,category,year,url = statuses[0]
                when = f' năm {year}' if year else ''
                add('catalog_redlist',f'Hồ sơ Sách đỏ Việt Nam{when} ghi phân hạng gì cho {subject}?',
                    [{'document_id':entity+':redlist','content':f'Hồ sơ Sách đỏ Việt Nam{when} phân hạng {label} ở mức {category}.',
                      'group':'conservation','source_url':url}],
                    (f'redlist:{r["assessments"][0][0]}',))

        applicable = defaultdict(list)
        for region, (_, anchor) in areas[entity].items():
            for metric in by_region[region]:
                if metric['availability']!='available_point_sample' or anchor:
                    applicable[metric['variable']].append(metric)
        for variable,options in sorted(applicable.items()):
            eligible = [m for m in options if roles[m['region_key']][0]==part]
            if eligible and name:
                metric = max(eligible,key=lambda m:(m['period_end'],m['period_start'],m['evidence_id']))
                doc, = measurement_evidence([metric])
                doc['document_id'] = 'measurement:'+metric['run_id']+':'+metric['evidence_id']+':'+variable
                add('catalog_environment',f'{metric["label"]} quanh một điểm ghi nhận {subject} từ '
                    f'{metric["period_start"]} đến trước {metric["period_end"]} là bao nhiêu theo nguồn?',
                    [doc],(roles[metric['region_key']][1],doc['document_id']))
        labels.append({'entity_id':entity,'group':table,'scientific_group':taxon,'scientific_name':name,
                       'common_name':r['common_name'],'taxonomy_matches':r['taxon_names'],
                       'source_url':docs[0]['source_url'],'source_fields':[d['source_field'] for d in docs],
                       'structured_redlist_profiles':[a[0] for a in r['assessments']],
                       'nominal_partition':part,'valid_vn_occurrences':occurrences.get(entity,0),
                       'linked_gee_regions':sorted(areas[entity]),'available_environmental_variables':sorted(applicable),
                       'source_verified':bool(name),'human_reviewed':False})
    return examples,labels


def leakage_keys(row):
    return (*row['source_keys'], *('content:'+digest(normal(e['content'])) for e in row['evidence']))


def split_rows(examples):
    # Remove wording, taxon and measurement reuse across partitions before sampling an evaluation.
    roles = defaultdict(set)
    for row in examples:
        for key in leakage_keys(row):
            roles[key].add(row['partition'])
    kept = [row for row in examples if all(len(roles[k])==1 for k in leakage_keys(row))]
    by_entity = defaultdict(list)
    for row in kept:
        if row['partition']=='validation':
            by_entity[row['entity_id']].append(row)
    choice, _ = select_validation(
        ({**rows[0],'source_table':rows[0]['catalog_group']} for rows in by_entity.values()), 24)
    held_keys = {key for _,row in choice for key in leakage_keys(row) if key.startswith('taxon:')}
    held = [row for row in kept if row['partition']=='validation' and held_keys.intersection(row['source_keys'])]
    held_source_keys = {key for row in held for key in leakage_keys(row)}
    # A source or spatial group reserved for promotion remains isolated from optimizer monitoring.
    held_examples = {r['example_id'] for r in held}
    result = {p:[] for p in PARTITIONS}
    for row in kept:
        if row['partition']=='validation' and held_source_keys.intersection(leakage_keys(row)):
            if row['example_id'] in held_examples:
                result['postselection'].append({**row,'partition':'postselection'})
        else:
            result[row['partition']].append(row)
    return result


def audit_splits(splits):
    roles = defaultdict(set)
    ids = set()
    for part in PARTITIONS:
        if {r['catalog_group'] for r in splits[part]} != set(SPECIES_TABLES):
            raise ValueError(f'Missing a taxonomic source group in {part}')
        for row in splits[part]:
            if row['partition']!=part or row['example_id'] in ids:
                raise ValueError('Invalid partition or duplicate example')
            ids.add(row['example_id'])
            for key in leakage_keys(row):
                roles[key].add(part)
    if any(len(partitions)>1 for partitions in roles.values()):
        raise ValueError('Taxon, evidence or spatial overlap across SFT partitions')


def add_refusal_examples(splits):
    for part,items in splits.items():
        identity = [r for r in items if r['kind']=='catalog_identity']
        selections,_ = select_validation(
            ({**r,'source_table':r['catalog_group']} for r in identity),72 if part=='train' else 24)
        for _,row in selections:
            question = row['question'] + ' Không có đoạn nguồn kèm theo yêu cầu này.'
            eid = 'catalog-refusal:'+digest([part,row['entity_id'],question])
            items.append({'example_id':eid,'entity_id':row['entity_id'],'partition':part,
                          'catalog_group':row['catalog_group'],'kind':'catalog_refusal',
                          'question':question,'answer':'Không đủ bằng chứng để trả lời.',
                          'evidence':[],'source_keys':row['source_keys'],'should_abstain':True,
                          'approved':True,'human_reviewed':False,'review_method':'source_verification',
                          'source_verified':True,
                          'source_review':{'example_id':eid,'audit_sha256':digest([])}})


def prepare(output, tokenizer_path, parent, previous, gee, resume):
    from tokenizers import Tokenizer

    if sha(parent)!=PARENT:
        raise ValueError('The confirmed native SFT checkpoint d4548e0a1a98 is required')
    previous_manifest = verify(previous)
    tokenizer_sha=sha(tokenizer_path)
    if previous_manifest['inputs']['tokenizer']!=tokenizer_sha:
        raise ValueError('Tokenizer differs from the reviewed dataset')
    binding={'previous':sha(previous/'manifest.json'),'tokenizer':tokenizer_sha,
             'spatial':{p:sha(gee/p/'qa.jsonl') for p in ('train','validation','test')},
             'code':{name:sha(Path(__file__).with_name(name)) for name in
                     ('catalog_sft.py','grounded_sft.py','grounded_answer.py','context.py','train.py',
                      'sft_training.py','assistant_context.py')}}
    if output.exists():
        old=verify(output)
        if not resume or old['inputs']!=binding:
            raise ValueError('Existing output differs. Choose a new path for a fresh database snapshot.')
        return old
    previous_entities={r['entity_id'].removeprefix('species:') for r in rows(previous/'train.jsonl')}
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='90s'")
        catalog=list(load_catalog(conn,schema))
        geography=load_geography(conn,schema)
    print(f'[Catalog] {len(catalog)} profiles, {len(geography[1])} species–GEE area links',flush=True)
    tokenizer=Tokenizer.from_file(str(tokenizer_path))
    examples,labels=catalog_rows(catalog,geography,spatial_roles(gee),previous_entities,tokenizer)
    splits=split_rows(examples)
    add_refusal_examples(splits)
    audit_splits(splits)
    coverage={}
    for table in SPECIES_TABLES:
        current=[r for r in labels if r['group']==table]
        coverage[table]={'profiles':len(current),
                         'with_vn_occurrence':sum(bool(r['valid_vn_occurrences']) for r in current),
                         'with_gee':sum(bool(r['linked_gee_regions']) for r in current),
                         'with_ndvi':sum('ndvi' in r['available_environmental_variables'] for r in current),
                         'with_air_humidity':sum('relative_humidity_pct' in r['available_environmental_variables'] for r in current)}
    selected={row['entity_id'] for part in PARTITIONS for row in splits[part]}
    for r in labels:
        r['sft_admitted']=r['entity_id'] in selected
    for table in coverage:
        coverage[table]['entities_with_sft_examples']=sum(r['group']==table and r['sft_admitted'] for r in labels)
    policy=SFTPolicy(learning_rate=5e-6,gradient_accumulation=4,max_epochs=1,eval_every=150,patience=4,
                     generation_budget=160,generation_validation_limit=96,min_paragraph_share=0.10)
    if sum(r['kind']=='paragraph_description' for r in splits['train'])/len(splits['train'])<policy.min_paragraph_share:
        raise ValueError('The catalog SFT is missing enough paragraph examples')
    selection,_=generation_validation(splits['validation'],policy.generation_validation_limit)
    final_selection,_=generation_validation(splits['test'],96)
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.catalog-sft-',dir=output.parent) as tmp:
        stage=Path(tmp)/'dataset'
        stage.mkdir()
        outputs={p+'.jsonl':splits[p] for p in PARTITIONS}
        outputs.update({'catalog-labels.jsonl':labels,'evaluation.jsonl':[r for _,r in selection],
                        'final-evaluation.jsonl':[r for _,r in final_selection]})
        for name, records in outputs.items():
            write_jsonl(stage/name, records)
        reviewed_sft_splits(stage/'train.jsonl',stage/'validation.jsonl')
        manifest={'kind':KIND,'inputs':binding,'training_ready':True,'training_executed':False,
                  'intended_parent_checkpoint_sha256':PARENT,'coverage':coverage,
                  'counts':{p:dict(Counter(r['kind'] for r in splits[p])) for p in PARTITIONS},
                  'files_sha256':{name:sha(stage/name) for name in outputs},
                  'training_policy':policy.to_dict(),'cross_partition_leakage_verified':True,
                  'human_reviewed':False,'final_test_used_for_selection':False}
        (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        os.rename(stage,output)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','verify'))
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--env-file',type=Path)
    parser.add_argument('--tokenizer',type=Path,default=Path('artifacts/tokenizers/stac-tokenizer-v1.json'))
    parser.add_argument('--parent',type=Path,default=Path('artifacts/releases/stac-native-sft-v1-local/model.pt'))
    parser.add_argument('--previous',type=Path,default=Path('datasets/stac-sft-reviewed-v1'))
    parser.add_argument('--gee',type=Path,default=Path('datasets/gee-qa-v1'))
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if args.action=='verify':
        manifest=verify(args.output)
        if manifest['kind']!=KIND:
            parser.error('Not a catalog dataset')
        audit_splits({p:list(rows(args.output/(p+'.jsonl'))) for p in PARTITIONS})
    else:
        if not args.execute or not args.env_file:
            parser.error('prepare requires --execute and --env-file')
        load_db_env(args.env_file)
        manifest=prepare(args.output,args.tokenizer,args.parent,args.previous,args.gee,args.resume)
    print(json.dumps({k:manifest[k] for k in ('kind','counts','coverage','intended_parent_checkpoint_sha256')},
                     ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
