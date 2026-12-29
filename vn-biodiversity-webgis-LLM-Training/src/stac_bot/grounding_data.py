"""Build source-bound QA and matched evidence swaps from the catalog and PostgreSQL."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql

from .assistant_context import measurement_evidence, measurement_record
from .catalog_sft import leakage_keys, load_geography, normal, spatial_groups
from .data import load_db_env, safe_source_url, settings
from .dataset import sha
from .evidence_facts import prepare_contrast, source_fact
from .gee_spatial import NEARBY_LIMIT_M, nearby_species_regions
from .grounded_sft import example, spatial_roles
from .grounding_gate import select_cases
from .paragraph_data import PARENT, digest
from .quality import SFTPolicy
from .reserve_scope import ndvi_reserve_links, reserve_documents, reserve_observation_links
from .sft_data import verify, write_jsonl
from .train import encode_sft, rows, select_validation

KIND = 'stac-grounding-80-sft-v1'
PARTS = ('train', 'validation', 'test')
AXES = {'profile', 'external', 'environment'}


def audit_splits(splits):
    keys, pairs = defaultdict(set), defaultdict(list)
    for part in PARTS:
        for row in splits[part]:
            if row['partition']!=part:
                raise ValueError('Partition mismatch')
            for key in leakage_keys(row):
                keys[key].add(part)
            if row.get('pair_id'):
                pairs[row['pair_id']].append(row)
    if any(len(parts)>1 for parts in keys.values()):
        raise ValueError('Shared taxon, DOI, evidence or geographic support across splits')
    for rows_in_pair in pairs.values():
        if (len(rows_in_pair)!=2 or len({r['partition'] for r in rows_in_pair})!=1
                or len({r['question'] for r in rows_in_pair})!=1
                or any(r['contrast_answer']!=other['answer'] for r,other in
                       zip(rows_in_pair,reversed(rows_in_pair),strict=True))):
            raise ValueError('Malformed evidence-swap pair')
        if any(row.get('contrast_fact') for row in rows_in_pair):
            for row,other in zip(rows_in_pair,reversed(rows_in_pair),strict=True):
                expected={'value':source_fact(row),'alternative':source_fact(other)}
                if row.get('contrast_fact')!=expected or expected['value']==expected['alternative']:
                    raise ValueError('Evidence-swap labels do not match the requested source facts')


def sql_evidence(conn, schema, catalog):
    from .corpus import clean_narrative
    from .provider_evidence import doi_key, has_name

    ident = sql.Identifier(schema)
    output = defaultdict(list)
    for table,pk,canonical,usage_key in conn.execute(sql.SQL("""
        SELECT source_table,species_id,canonical_name,gbif_usage_key FROM {s}.gbif_taxonomy_cache
        WHERE match_type='EXACT' AND gbif_usage_key>0 AND canonical_name IS NOT NULL
        ORDER BY source_table,species_id
    """).format(s=ident)):
        entity=f'{table}:{pk}'
        label=catalog.get(entity)
        if not label or normal(canonical) not in {normal(label['scientific_name']),normal(label['scientific_group'])}:
            continue
        output[entity].append({
            'document_id':f'gbif:taxon:{usage_key}', 'group':'external','provider':'GBIF',
            'source_url':f'https://www.gbif.org/species/{usage_key}',
            'content':f'GBIF đối chiếu chính xác {canonical} với mã taxon {usage_key}.',
            'key':f'gbif:taxon:{usage_key}', 'topic':'mã taxon GBIF',
        })
    for entity,title,content,provider,doi,year in conn.execute(sql.SQL("""
        SELECT entity_id,title,content,source_name,metadata::jsonb->>'doi',
               metadata::jsonb->>'publication_year'
        FROM {s}.assistant_corpus_embeddings
        WHERE source_name IN ('Europe PMC','Crossref') AND visibility IN ('public','authenticated')
        ORDER BY entity_id,source_name,document_id
    """).format(s=ident)):
        entity=(entity or '').removeprefix('species:')
        label=catalog.get(entity)
        doi=doi_key(doi)
        if not label or not doi or not re.fullmatch(r'\d{4}',year or ''):
            continue
        name=label['scientific_name']
        if has_name(title,name) or has_name(content,name):
            output[entity].append({
                'document_id':f'doi:{doi}:indexed','group':'literature','provider':provider,
                'source_url':f'https://doi.org/{doi}', 'key':f'doi:{doi}', 'topic':'thông tin thư mục',
                'content':f'Tài liệu DOI {doi} có nhắc đến {name} và được xuất bản năm {year}.',
            })
    if not conn.execute('SELECT to_regclass(%s)',(schema+'.assistant_literature_species',)).fetchone()[0]:
        return output
    for entity,printed,doi,year,metadata in conn.execute(sql.SQL("""
        SELECT s.entity_id,s.scientific_name,a.doi,a.publication_year,a.metadata
        FROM {s}.assistant_literature_species s JOIN {s}.assistant_literature_articles a USING(doi)
        ORDER BY 1,3
    """).format(s=ident)):
        entity=entity.removeprefix('species:')
        label=catalog.get(entity)
        if not label or normal(printed)!=normal(label['scientific_name']) or not year:
            continue
        providers={'europepmc':'Europe PMC','crossref':'Crossref'}
        for provider in dict.fromkeys(metadata.get('providers', [])):
            if provider not in providers:
                continue
            output[entity].append({
                'document_id':f'doi:{doi}:{provider}','group':'literature','provider':providers[provider],
                'source_url':f'https://doi.org/{doi}', 'key':f'doi:{doi}', 'topic':'thông tin thư mục',
                'content':f'Tài liệu DOI {doi} có liên kết với hồ sơ {printed} và được xuất bản năm {year}.',
            })
    for entity,name,doi,heading,content,url,license_url in conn.execute(sql.SQL("""
        SELECT s.entity_id,s.scientific_name,t.doi,t.heading,t.content,t.source_url,t.license_url
        FROM {s}.assistant_literature_species s JOIN {s}.assistant_literature_sections t USING(doi)
        WHERE t.kind='open_fulltext' AND t.license_url IS NOT NULL ORDER BY s.entity_id,t.doi,t.ordinal
    """).format(s=ident)):
        entity=entity.removeprefix('species:')
        label=catalog.get(entity)
        if (not label or normal(name)!=normal(label['scientific_name']) or not safe_source_url(url)
                or not re.match(r'^https?://creativecommons\.org/(?:licenses/by/|publicdomain/zero/)',license_url,re.I)):
            continue
        sentence=next((s.strip() for s in re.split(r'(?<=[.!?])\s+',clean_narrative(content))
                       if s.strip().endswith(('.', '!', '?')) and 8<=len(s.split())<=36 and has_name(s,name)),None)
        if sentence:
            output[entity].append({
                'document_id':f'doi:{doi}:open:{digest(sentence)[:12]}','group':'literature',
                'provider':'PubMed Central','source_url':url,'key':f'doi:{doi}',
                'topic':'toàn văn mở','content':sentence,'license_url':license_url,'heading':heading,
            })
    return output


def external_rows(catalog, evidence, tokenizer):
    for entity,documents in sorted(evidence.items()):
        label = catalog[entity]
        part = label['nominal_partition']
        name = label['scientific_name']
        used = set()
        for doc in documents:
            record_key=doc['key'],doc['topic']
            if record_key in used:
                continue
            used.add(record_key)
            if doc['topic']=='mã taxon GBIF':
                question=f'Hồ sơ GBIF cung cấp mã taxon nào cho {name}?'
            elif doc['topic']=='hạng iNaturalist':
                question=f'iNaturalist xếp {name} vào hạng phân loại nào?'
            elif doc['topic']=='phân hạng IUCN':
                question=f'Đánh giá IUCN được trích dẫn ghi phân hạng gì cho {name}?'
            elif doc['topic']=='toàn văn mở':
                question=f'Trích câu nói về {name} trong đoạn toàn văn mở đang được dẫn.'
            else:
                question=f'Tài liệu được dẫn cho {name} xuất bản năm nào và có DOI gì?'
            row = example(entity,part,'verified_external',question,[doc],tokenizer,
                          source_keys=['taxon:'+label['scientific_group'],doc['key']])
            if row:
                yield {**row,'quality_axis':'external','catalog_group':label['group']}


def evidence_pairs(geography, gee, tokenizer):
    _,_,values,overlap=geography
    existing=spatial_roles(gee)
    measured=defaultdict(list)
    for record in values:
        metric=measurement_record(record,'Vùng ghi nhận')
        if metric and metric['source_url']:
            measured[metric['region_key'],metric['variable'],metric['source_name'],metric['availability']].append(metric)
    roles=spatial_groups({key[0] for key in measured},overlap,existing)
    for key,metrics in sorted(measured.items()):
        region,variable,*_=key
        part,geo=roles[region]
        if not part:
            continue
        metrics=sorted(metrics,key=lambda m:(m['period_start'],m['evidence_id']))
        seen=set()
        unique=[]
        for metric in metrics:
            signature=(metric['period_start'],metric['period_end'])
            if signature not in seen:
                seen.add(signature)
                unique.append(metric)
        for i in range(0,len(unique)-1,2):
            left,right=unique[i:i+2]
            if format(left['value'],'.4g')==format(right['value'],'.4g'):
                continue
            question=f'Theo nguồn, {left["label"].casefold()} ở vùng và kỳ đang xem là bao nhiêu?'
            pair=[]
            for metric in (left,right):
                doc,=measurement_evidence([metric])
                doc['document_id']=f'gee:{metric["run_id"]}:{metric["evidence_id"]}:{variable}'
                row=example(f'gee-region:{region}',part,'verified_environment_swap',question,[doc],tokenizer,
                            source_keys=(geo,doc['document_id']))
                if row:
                    pair.append(row)
            if len(pair)==2:
                yield from mark_pair(pair,'environment','gee')


def reserve_ndvi_rows(links, values, roles, catalog, tokenizer):
    """Build QA only for species and dates supported by the complete provenance chain."""
    records = defaultdict(list)
    for record in values:
        metric = measurement_record(record, 'Vùng đo trong hồ sơ khu bảo tồn')
        if metric and metric['variable'] == 'ndvi' and metric['source_url'] and metric['availability'] == 'available':
            records[metric['region_key']].append(metric)
    for table, species_id, reserve_id, name, url, region, occurrence, count in links:
        entity = f'{table}:{species_id}'
        label = catalog.get(entity)
        if not label or not label['scientific_name']:
            continue
        from .catalog_sft import entity_partition
        part = entity_partition('nature_reserves', reserve_id)
        if part != label['nominal_partition']:
            continue
        area = {'id': reserve_id, 'name': name, 'source_url': url}
        # These counts come from the shared footprint, so retain that narrower scope.
        documents = reserve_documents(area, {**label, 'id': entity},
                                      {'record_count': count, 'occurrence_ids': [occurrence]})
        if {doc['group'] for doc in documents} != {'species', 'area', 'occurrence'}:
            continue
        source_keys = [f"taxon:{label['scientific_group']}", f'reserve:{reserve_id}', f'gbif:occurrence:{occurrence}']
        if region is None:
            question = (f"Tên khoa học của {label['common_name']} là gì và kho có bao nhiêu bản ghi "
                        f"GBIF của loài trong ranh giới {name}?")
            row = example(entity, part, 'reserve_species', question, documents, tokenizer, source_keys=source_keys)
            if row:
                yield {**row, 'quality_axis': 'profile', 'catalog_group': 'reserve_gee',
                       'reserve_ndvi': {'reserve_id': reserve_id, 'region_key': None, 'value': None}}
            continue
        if region not in records or region not in roles or roles[region][0] != part:
            continue
        _, spatial_key = roles[region]
        citation = next(doc for doc in documents if doc['group'] == 'occurrence')
        citation['content'] = (f"Qua các kỳ đã lưu, có {count} bản ghi GBIF của {label['scientific_name']} "
                               f"tại các điểm đồng thời thuộc vùng đo GEE và ranh giới {name}.")
        citation['document_id'] += ':' + region
        citation['provenance']['region_key'] = region
        metric = max(records[region], key=lambda r: (r['period_end'], r['period_start'], r['evidence_id']))
        measurement, = measurement_evidence([metric], 'reserve')
        measurement['document_id'] = f"gee:{metric['run_id']}:{metric['evidence_id']}:ndvi"
        question = (f"Tên khoa học của {label['common_name']} là gì và có bao nhiêu bản ghi GBIF thuộc cả {name} "
                    f"và vùng đo GEE? NDVI trong vùng đo từ {metric['period_start']} "
                    f"đến trước {metric['period_end']} là bao nhiêu?")
        row = example(entity, part, 'reserve_ndvi', question, [*documents, measurement], tokenizer,
                      source_keys=(*source_keys, spatial_key, measurement['document_id']))
        if row:
            yield {**row, 'quality_axis': 'environment', 'catalog_group': 'reserve_gee',
                   'reserve_ndvi': {'reserve_id': reserve_id, 'region_key': region, 'value': metric['value']}}


def species_measurement_options(geography, nearby):
    _, exact, values, _ = geography
    by_region = defaultdict(list)
    options = defaultdict(lambda: defaultdict(list))
    for row in values:
        metric = measurement_record(row, 'Vùng đo')
        if metric and metric['source_url']:
            by_region[metric['region_key']].append(metric)
    direct = set()
    for table, species_id, region, _, anchor in exact:
        entity = f'{table}:{species_id}'
        for metric in by_region[region]:
            if metric['availability'] == 'available' or anchor:
                direct.add((entity, metric['variable']))
                options[entity][metric['variable']].append({**metric, 'match_type': 'covered'})
    for table, species_id, region, distance in nearby:
        entity = f'{table}:{species_id}'
        for metric in by_region[region]:
            if ((entity, metric['variable']) not in direct and metric['availability'] == 'available'
                    and metric['spatial_support'] != 'native_grid_pixel_at_occurrence'):
                options[entity][metric['variable']].append({**metric, 'match_type': 'nearby',
                                                           'distance_m': min(NEARBY_LIMIT_M, max(1, round(distance)))})
    return options


def species_measurement_rows(options, roles, catalog, tokenizer, existing):
    """Add source-cited QA under the existing taxon and geographic split rules."""
    for entity, variables in sorted(options.items()):
        label = catalog.get(entity)
        if not label or not label['scientific_name']:
            continue
        part = label['nominal_partition']
        for variable, candidates in sorted(variables.items()):
            eligible = [metric for metric in candidates if roles.get(metric['region_key'], (None,))[0] == part]
            if not eligible or (entity, variable) in existing:
                continue
            metric = max(eligible, key=lambda m: (-m.get('distance_m', 0), m['period_end'], m['period_start'],
                                                 m['region_key'], m['evidence_id']))
            doc, = measurement_evidence([metric], show_engine=False)
            doc['document_id'] = f"measurement:{metric['run_id']}:{metric['evidence_id']}:{variable}"
            scope = 'tại vùng đo lân cận' if metric['match_type'] == 'nearby' else 'tại vùng đo chứa điểm ghi nhận'
            question = (f"{metric['label']} {scope} của {label['scientific_name']} từ {metric['period_start']} "
                        f"đến trước {metric['period_end']} là bao nhiêu?")
            row = example(entity, part, 'species_environment_link', question, [doc], tokenizer,
                          source_keys=(f"taxon:{label['scientific_group']}", roles[metric['region_key']][1], doc['document_id']))
            if row:
                yield {**row, 'quality_axis': 'environment', 'catalog_group': label['group'],
                       'measurement_match': {key: metric[key] for key in ('region_key', 'variable', 'match_type', 'distance_m')
                                             if key in metric}}


def mark_pair(pair, axis, group):
    pair_id=digest([row['example_id'] for row in pair])
    return [{**row,'pair_id':pair_id,'contrast_answer':other['answer'],'quality_axis':axis,'catalog_group':group,
             'contrast_fact':{'value':source_fact(row,axis),'alternative':source_fact(other,axis)}}
            for row,other in zip(pair,reversed(pair),strict=True)]


def identity_pairs(records, tokenizer, axis, kind, question):
    """A source change must also change the species name or external record, not only a number."""
    groups=defaultdict(list)
    used=set()
    for row in sorted(records,key=lambda r:r['example_id']):
        if row['kind']!=kind or row['entity_id'] in used or len(row['evidence'])!=1:
            continue
        if axis=='external' and row['evidence'][0].get('provider')!='GBIF':
            continue
        used.add(row['entity_id'])
        groups[row['partition'],row['catalog_group']].append(row)
    for (part,group),eligible in sorted(groups.items()):
        limit=40 if part=='train' else 12
        for first,second in zip(eligible[:2*limit:2],eligible[1:2*limit:2]):
            if first['answer']==second['answer'] or set(first['source_keys']) & set(second['source_keys']):
                continue
            pair=[]
            for row in (first,second):
                original=row['evidence'][0]
                value=source_fact(row,axis)
                text=f'Tên khoa học của loài là {value}.' if axis=='profile' else f'Mã taxon theo GBIF là {value}.'
                focused={**original,'original_content':original['content'],'content':text}
                pair.append(example(row['entity_id'],part,'verified_'+axis+'_swap',question,[focused],tokenizer,
                                    source_keys=row['source_keys']))
            if all(pair):
                yield from mark_pair(pair,axis,group)


def collect_api(catalog, limit, providers):
    """Query a bounded public taxon sample. Store validated facts, never raw responses."""
    from .provider_evidence import inaturalist_taxon_document, provider_documents
    from .sources import configured_providers, lookup

    eligible=[r for r in catalog.values() if r['scientific_name'] and
              r.get('scientific_group')==normal(r['scientific_name'])]
    chosen,_=select_validation(
        ({**r,'source_table':r['group']+':'+r['nominal_partition']} for r in eligible),limit)
    rows,stats=[],Counter()
    ready=set(configured_providers())
    for name in providers:
        if name not in ready:
            stats[name+':unconfigured']+=1
            continue
        for _,label in chosen:
            entity,scientific=label['entity_id'],label['scientific_name']
            try:
                response=lookup(name,scientific)
                if name=='inaturalist':
                    docs=[]
                    for taxon in response['data'].get('results',[]):
                        match=inaturalist_taxon_document(scientific,taxon,'species:'+entity)
                        if not match or taxon.get('rank')!='species':
                            continue
                        docs.append({**match,'provider':'iNaturalist','topic':'hạng iNaturalist',
                                     'key':match['document_id'],
                                     'content':f'iNaturalist xếp {scientific} vào hạng loài.'})
                else:
                    docs=[{**doc,'provider':'IUCN Red List','topic':'phân hạng IUCN','key':doc['document_id']}
                          for doc in provider_documents(name,scientific,response,'species:'+entity)
                          if doc.get('assessment_id')]
                rows.extend({'entity_id':entity,'scientific_name':scientific,'document':doc} for doc in docs[:1])
                stats[name+(':matched' if docs else ':no_exact_result')]+=1
            except Exception as exc:
                stats[name+':'+type(exc).__name__]+=1
                if stats[name+':'+type(exc).__name__]>=2:
                    break
    return {'kind':'stac-verified-taxon-api-v1','rows':rows,'status_counts':dict(stats)}


def prune(examples):
    roles=defaultdict(set)
    for row in examples:
        for key in leakage_keys(row):
            roles[key].add(row['partition'])
    admitted=[r for r in examples if all(len(roles[k])==1 for k in leakage_keys(r))]
    pair_counts=Counter(r['pair_id'] for r in admitted if r.get('pair_id'))
    return [r for r in admitted if not r.get('pair_id') or pair_counts[r['pair_id']]==2]


def prepare(output, catalog_path, gee, parent, tokenizer_path, api, resume):
    from tokenizers import Tokenizer
    source=verify(catalog_path)
    if sha(parent)!=PARENT or source['inputs']['tokenizer']!=sha(tokenizer_path):
        raise ValueError('Parent or tokenizer differs from the retained native release')
    inputs={'catalog':sha(catalog_path/'manifest.json'),'tokenizer':sha(tokenizer_path),
            'api':sha(api) if api else None,'spatial':{p:sha(gee/p/'qa.jsonl') for p in PARTS},
            'code':{name:sha(Path(__file__).with_name(name)) for name in
                    ('grounding_data.py','grounding_gate.py','evidence_facts.py','sft_training.py','quality.py',
                     'grounded_answer.py','assistant_context.py','gee_spatial.py','reserve_scope.py','model.py')}}
    if output.exists():
        old=verify(output)
        if not resume or old['inputs']!=inputs:
            raise ValueError('Existing frozen dataset differs')
        return old
    catalog={r['entity_id']:r for r in rows(catalog_path/'catalog-labels.jsonl')}
    tokenizer=Tokenizer.from_file(str(tokenizer_path))
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='90s'")
        external=sql_evidence(conn,schema,catalog)
        geography=load_geography(conn,schema)
        nearby_links = nearby_species_regions(conn, schema, {row['group'] for row in catalog.values()})
        reserve_links=ndvi_reserve_links(conn,schema)
        reserve_observations=reserve_observation_links(conn,schema)
    api_status={}
    if api:
        capture=json.loads(api.read_text(encoding='utf-8'))
        if capture['kind']!='stac-verified-taxon-api-v1':
            raise ValueError('Wrong API capture')
        api_status=capture['status_counts']
        for item in capture['rows']:
            entity,doc=item['entity_id'],item['document']
            if (item['scientific_name']==catalog.get(entity,{}).get('scientific_name')
                    and safe_source_url(doc.get('source_url'))):
                external[entity].append(doc)
    original=[]
    for part in PARTS:
        for row in rows(catalog_path/(part+'.jsonl')):
            axis=('refusal' if row.get('should_abstain') else
                  'environment' if row['kind']=='catalog_environment' else 'profile')
            original.append({**row,'quality_axis':axis})
    by_role={p:defaultdict(list) for p in PARTS}
    for row in external_rows(catalog,external,tokenizer):
        by_role[row['partition']][row['catalog_group']].append(row)
    # Keep the original verified species/paragraph/refusal data and a bounded API supplement.
    supplements=[row for p in PARTS for group in by_role[p].values()
                 for row in sorted(group,key=lambda r:r['example_id'])[:160 if p=='train' else 32]]
    pairs=list(evidence_pairs(geography,gee,tokenizer))
    pairs.extend(identity_pairs(original,tokenizer,'profile','catalog_identity',
                                'Theo hồ sơ đang xem, loài có tên khoa học là gì?'))
    pairs.extend(identity_pairs(supplements,tokenizer,'external','verified_external',
                                'Nguồn GBIF đang xem ghi mã taxon nào cho loài trong hồ sơ?'))
    _, _, measurements, overlap = geography
    roles = spatial_groups({row[0] for row in measurements}, overlap, spatial_roles(gee))
    existing_measurements = {(row['entity_id'], doc.get('variable_key')) for row in original
                             if row['kind'] == 'catalog_environment' for doc in row['evidence']}
    environment_examples = list(species_measurement_rows(species_measurement_options(geography, nearby_links),
                                                        roles, catalog, tokenizer, existing_measurements))
    offered = list(reserve_ndvi_rows(reserve_links, measurements, roles, catalog, tokenizer))
    measured_pairs = {(r['entity_id'], r['reserve_ndvi']['reserve_id']) for r in offered}
    remaining = [link for link in reserve_observations if (f'{link[0]}:{link[1]}', link[2]) not in measured_pairs]
    reserve_examples = offered + list(reserve_ndvi_rows(remaining, measurements, roles, catalog, tokenizer))
    admitted=prune([*original,*supplements,*pairs,*reserve_examples,*environment_examples])
    splits={p:[r for r in admitted if r['partition']==p] for p in PARTS}
    audit_splits(splits)
    suites={'evaluation':select_cases(splits['validation'],144),'final-evaluation':select_cases(splits['test'],144)}
    for row in admitted:
        if row.get('contrast_fact'):
            encoding=encode_sft(row,tokenizer,512)
            if len(prepare_contrast(encoding,row,tokenizer).negative_ids)>512:
                raise ValueError('Swapped fact exceeds the native context')
    for name,suite in suites.items():
        counts=Counter(r['quality_axis'] for r in suite)
        if any(counts[k]<10 for k in AXES|{'refusal'}) or sum(bool(r.get('pair_id')) for r in suite)<20:
            raise ValueError(f'Underrepresented held-out evidence in {name}: {dict(counts)}')
    policy=SFTPolicy(learning_rate=2e-5,gradient_accumulation=4,max_epochs=1.0,eval_every=150,patience=3,
                     generation_budget=160,generation_validation_limit=144,min_paragraph_share=0.08)
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.grounding-',dir=output.parent) as tmp:
        stage=Path(tmp)/'dataset'
        stage.mkdir()
        files={p+'.jsonl':value for p,value in {**splits,**suites}.items()}
        for name,records in files.items():
            write_jsonl(stage/name,records)
        manifest={'kind':KIND,'inputs':inputs,'training_ready':True,
                  'intended_parent_checkpoint_sha256':PARENT,'training_policy':policy.to_dict(),
                  'counts':{k:dict(Counter(r['quality_axis'] for r in records)) for k,records in {**splits,**suites}.items()},
                  'contrast_pairs':{k:sum(bool(r.get('pair_id')) for r in records)//2 for k,records in {**splits,**suites}.items()},
                  'reserve_ndvi':{'database_links':len(reserve_links),
                                  'admitted':{k:{'measured':sum(r['kind']=='reserve_ndvi' for r in v),
                                                 'blank':sum(r['kind']=='reserve_species' for r in v)}
                                              for k,v in {**splits,**suites}.items()}},
                  'species_environment_labels':{k:dict(Counter(r['measurement_match']['match_type']
                                                               for r in v if r.get('measurement_match')))
                                                for k,v in {**splits,**suites}.items()},
                  'external_providers':dict(Counter(d['provider'] for r in admitted if r['quality_axis']=='external'
                                                    for d in r['evidence'])),
                  'api_status':api_status,'files_sha256':{name:sha(stage/name) for name in files},
                  'release_target':0.8,'training_executed':False}
        (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        os.rename(stage,output)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','capture'))
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--catalog',type=Path,default=Path('datasets/stac-catalog-sft-v1'))
    parser.add_argument('--gee',type=Path,default=Path('datasets/gee-qa-v1'))
    parser.add_argument('--parent',type=Path,default=Path('artifacts/releases/stac-native-sft-v1-local/model.pt'))
    parser.add_argument('--tokenizer',type=Path,default=Path('artifacts/tokenizers/stac-tokenizer-v1.json'))
    parser.add_argument('--api',type=Path)
    parser.add_argument('--api-limit',type=int,default=18)
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--execute',action='store_true',required=True)
    args=parser.parse_args()
    load_db_env(args.env_file)
    if args.action=='capture':
        if not 1<=args.api_limit<=36:
            parser.error('--api-limit must be 1–36')
        if args.output.exists():
            raise FileExistsError('Choose a new API snapshot path')
        verify(args.catalog)
        catalog={r['entity_id']:r for r in rows(args.catalog/'catalog-labels.jsonl')}
        result=collect_api(catalog,args.api_limit,('inaturalist','iucn'))
        args.output.parent.mkdir(parents=True,exist_ok=True)
        with args.output.open('x',encoding='utf-8') as fp:
            json.dump(result,fp,ensure_ascii=False,indent=2)
        result={'api_status':result['status_counts'],'records':len(result['rows'])}
    else:
        result=prepare(args.output,args.catalog,args.gee,args.parent,args.tokenizer,args.api,args.resume)
        result={k:result[k] for k in ('counts','contrast_pairs','external_providers','api_status','release_target','reserve_ndvi',
                                      'species_environment_labels') if k in result}
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
