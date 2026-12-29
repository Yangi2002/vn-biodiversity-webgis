"""Prepare source-verified Assistant SFT and seven reserved regression cases (read-only PostgreSQL)."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from .dataset import sha
from .grounded_answer import GENERATION_BUDGET, PROMPT_STYLE, profile_documents, validate_draft
from .paragraph_data import PARENT, digest
from .sft_data import verify, write_jsonl
from .train import encode_sft, render_prompt, reviewed_sft_splits, rows

KIND = 'stac-grounded-assistant-sft-v1'
PLANT = 'plant_db_vn:PLANT-VN-01123'
TURTLES = ('animal_db_vn:ANIMAL-VN-00584', 'animal_db_vn:ANIMAL-VN-00583', 'animal_db_vn:ANIMAL-VN-01696')
AREA = {'kind': 'area', 'south': 10.300275, 'north': 10.310275, 'west': 106.249042, 'east': 106.259042}
QUERIES = {
    'air_temperature_c': 'nhiệt độ không khí', 'soil_water_0_7cm': 'độ ẩm đất',
    'soil_temperature_0_7cm_c': 'nhiệt độ đất', 'ndvi': 'chỉ số NDVI',
    'precipitation_mm': 'lượng mưa ERA5-Land', 'observed_precipitation_mm': 'lượng mưa CHIRPS',
    'lst_day_c': 'nhiệt độ bề mặt ban ngày', 'lst_night_c': 'nhiệt độ bề mặt ban đêm',
    'fraction_trees': 'tỷ lệ lớp cây thân gỗ', 'fraction_water': 'tỷ lệ lớp mặt nước',
    'fraction_flooded_vegetation': 'tỷ lệ thực vật ngập nước',
}


def example(entity, partition, kind, question, documents, tokenizer, *, source_keys=(), case=None,
            optional_groups=()):
    """Admit only complete citations that round-trip through the actual serving prompt."""
    from .context import pack
    from .data import safe_source_url

    usable = [{**doc, 'source_url': safe_source_url(doc.get('source_url'))} for doc in documents]
    if not usable or any(not doc['source_url'] for doc in usable):
        return None
    selected, omitted = pack(question, usable, tokenizer, 512, GENERATION_BUDGET, prompt_style=PROMPT_STYLE)
    if omitted or len(selected) != len(usable):
        return None
    targets = [doc for doc in selected if doc['group'] not in optional_groups]
    answer = '\n\n'.join(f"{doc['content']} [{doc['number']}]" for doc in targets)
    required = [doc['document_id'] for doc in targets]
    if validate_draft({'answer': answer, 'sources': selected, 'finish_reason': 'eos'}, required_sources=required):
        return None
    if len(tokenizer.encode(' '+answer).ids)+1 > GENERATION_BUDGET:
        return None
    row = {'entity_id': entity, 'partition': partition, 'kind': kind, 'question': question, 'evidence': selected,
           'answer': answer, 'prompt_style': PROMPT_STYLE, 'required_sources': required,
           'source_keys': sorted(set(source_keys)), 'evaluation_group': 'grounded_focus',
           'approved': True, 'human_reviewed': False, 'review_method': 'source_verification',
           'source_verified': True, 'should_abstain': False}
    if case:
        row['case_id'] = case
    row['example_id'] = 'grounded:'+digest(row)
    row['source_review'] = {'example_id': row['example_id'], 'audit_sha256': digest(selected)}
    encode_sft(row, tokenizer, 512)
    return row


def spatial_roles(directory):
    regions, groups = {}, {}
    for part in ('train', 'validation', 'test'):
        for row in rows(directory/part/'qa.jsonl'):
            region, group = row['region_key'], row['spatial_group']
            if regions.setdefault(region, (part, group)) != (part, group) or groups.setdefault(group, part) != part:
                raise ValueError('Frozen GEE groups cross partitions')
    return regions


def frozen_cases(tokenizer):
    from .assistant_context import environmental_context, measurement_evidence
    from .evidence import evidence_bundle
    from .map_context import AreaSelection, PointSelection, load_map_context
    from .presentation import display_intent

    cases = (
        ('ba_ba_gai', 'Cho tôi thông tin về con Ba ba gai?', TURTLES[0], None, None),
        ('ba_ba_nam_bo_selected_text_only',
         'cho thông tin con Ba ba nam bộ nhưng không cần hiện thị bản đồ hay hình ảnh chỉ cần text?', TURTLES[1], None, None),
        ('auto_environment', 'Nhiệt độ và độ ẩm đất của cây Đầu lân tháng 6 năm 2024?', PLANT, None, 'environment'),
        ('map_point', 'Nhiệt độ ở điểm này?', PLANT, PointSelection(kind='point', occurrence_key='4516254619'), 'environment'),
        ('map_area', 'Nhiệt độ trong vùng khoanh tháng 6 năm 2024?', PLANT, AreaSelection(**AREA), 'environment'),
        ('map_area_followup', 'Độ ẩm đất thì sao?', PLANT,
         AreaSelection(**AREA, period={'start': '2024-06-01', 'end': '2024-07-01'}), 'environment'),
        ('map_landcover', 'Tỷ lệ lớp phủ và mặt nước trong vùng tháng 6 năm 2024?', PLANT, AreaSelection(**AREA), 'environment'),
    )
    output, held_regions, held_names = [], set(), set()
    for name, prompt, entity, selection, topic in cases:
        question, _ = display_intent(prompt)
        table, key = entity.split(':', 1)
        bundle = evidence_bundle(question, source_table=table, species_id=key)
        species = bundle.get('species') or {}
        if species.get('status') != 'found' or not species.get('scientific_name'):
            raise ValueError('Cannot freeze identified species for '+name)
        held_names.add(species['scientific_name'].casefold().strip())
        region_keys = set((bundle.get('linked_regions') or {}).get('gee_regions', []))
        evidence = []
        if topic == 'environment':
            scope = None
            occurrence = None
            if selection:
                info, occurrence, regions = load_map_context(selection, species, question)
                scope = (info, regions)
                region_keys.update(regions)
            context, metrics = environmental_context(question, bundle, map_scope=scope)
            if not metrics or context['missing']:
                raise ValueError('Missing a required local GEE variable for '+name)
            evidence = measurement_evidence(metrics, selection.kind if selection else None)
            if occurrence:
                # Scope evidence is shown to the model as context, even for a measurement-only question.
                occurrence['source_url'] = occurrence.get('source_url') or 'https://www.gbif.org/occurrence/search'
                evidence.append(occurrence)
        else:
            local = [d for d in bundle['documents'] if d.get('entity_id')=='species:'+entity and d.get('group')=='species']
            evidence = profile_documents(question, local, tokenizer)
            for doc in evidence:
                if doc['source_field'] == 'identity' and not doc.get('source_url'):
                    doc['source_url'] = next((d['source_url'] for d in evidence if d.get('source_url')), None)
            if len(evidence) < 3:
                raise ValueError('Incomplete species evidence for '+name)
        held_regions.update(region_keys)
        row = example(entity, 'postselection', 'grounded_'+(topic or 'profile'), question, evidence,
                      tokenizer, source_keys=region_keys, case=name, optional_groups=('occurrence',))
        if row is None:
            raise ValueError('Source or token budget failed for '+name)
        output.append(row)
    held_names.add('amyda ornata')
    return output, held_regions, held_names


def source_rows(spatial, blocked_groups, excluded_names, tokenizer):
    """Read VN source evidence and join only database-confirmed occurrence/species matches."""
    import psycopg
    from psycopg import sql
    from .assistant_context import measurement_evidence, measurement_record
    from .data import safe_source_url, settings
    from .map_context import AreaSelection, load_map_context, observation_day
    from .retrieval import SPECIES_TABLES

    eligible = {region: role for region, role in spatial.items() if role[0]!='test' and role[1] not in blocked_groups}
    if not eligible:
        raise ValueError('No unreserved regions for fitting')
    dsn, schema = settings()
    ident = sql.Identifier(schema)
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='30s'")
        measures = conn.execute(sql.SQL('''
            SELECT DISTINCT ON (e.region_key,e.variable,e.period_start,e.period_end,e.source_id)
                e.region_key,e.variable,e.value,e.unit,e.period_start,e.period_end,e.source_id,e.catalog_url,
                e.availability,e.spatial_support,e.run_id,e.evidence_id
            FROM {s}.gee_environmental_values e JOIN {s}.gee_regions r USING(region_key)
            JOIN {s}.gee_boundaries b USING(boundary_sha256)
            WHERE b.country_code='VN' AND e.region_key=ANY(%s) AND e.variable=ANY(%s)
              AND e.static_reference IS FALSE AND e.period_start IS NOT NULL AND e.period_end IS NOT NULL
            ORDER BY e.region_key,e.variable,e.period_start,e.period_end,e.source_id,
                CASE e.availability WHEN 'available' THEN 0 WHEN 'available_point_sample' THEN 1 ELSE 2 END,
                e.evidence_id
        ''').format(s=ident), (list(eligible), list(QUERIES))).fetchall()
        links = conn.execute(sql.SQL('''
            SELECT DISTINCT g.region_key, o.gbif_occurrence_key::text, o.observed_date, o.occurrence_url,
                m.source_table, m.species_id::text, o.latitude, o.longitude
            FROM {s}.gee_region_occurrences g JOIN {s}.gbif_occurrences o USING(gbif_occurrence_key)
            JOIN {s}.species_gbif_occurrence_matches m USING(gbif_occurrence_key)
            WHERE g.region_key=ANY(%s) AND upper(o.source_payload::jsonb->>'countryCode')='VN'
            ORDER BY 1,2,5,6
        ''').format(s=ident), (list(spatial),)).fetchall()
        species = {}
        for table, key in sorted({(link[4],link[5]) for link in links if link[4] in SPECIES_TABLES}):
            person = conn.execute(sql.SQL('SELECT ten_viet_nam, ten_latin FROM {}.{} WHERE species_id=%s')
                                  .format(ident,sql.Identifier(table)), (key,)).fetchone()
            if person and person[1]:
                species[table,key] = person

    anchors, memberships = defaultdict(list), defaultdict(set)
    for region, key, observed, url, table, pk, latitude, longitude in links:
        profile = species.get((table,pk))
        if not profile:
            continue
        scientific = profile[1].strip().casefold()
        memberships[scientific].add(spatial[region][0] if region in eligible else 'reserved')
        anchors[region].append((key, observed, url, table, pk, profile, scientific, latitude, longitude))

    by_period = defaultdict(list)
    contrast = defaultdict(list)
    last_period = defaultdict(set)
    output = []
    for record in measures:
        region, variable, value, _, start, end, source, url, availability, _, run, evidence = record
        by_period[region,start,end].append(record)
        period = f'kỳ {start} đến trước {end}'
        part, group = eligible[region]
        metric = measurement_record(record, 'Vùng ghi nhận')
        if metric:
            docs = measurement_evidence([metric])
            kind = 'grounded_environment'
            question = f'Theo {source}, {QUERIES[variable]} tại vùng ghi nhận trong {period} là bao nhiêu?'
            if (end-start).days in (28,29,30,31) and variable in ('air_temperature_c','soil_water_0_7cm','ndvi','fraction_water'):
                contrast[region,variable,source].append((metric['value'],docs))
        elif str(availability)=='missing' and value is None and safe_source_url(url):
            docs = [{'document_id': 'missing:'+str(evidence), 'group': 'missing', 'source_url': url,
                     'content': f'Nguồn {source} thiếu số liệu {QUERIES[variable]} tại vùng ghi nhận trong {period}.',
                     'run_id': str(run), 'evidence_id': str(evidence), 'region_key': region}]
            kind = 'grounded_missing'
            question = f'Nguồn {source} có số liệu {QUERIES[variable]} trong {period} ở vùng này không?'
        else:
            continue
        row = example('gee-region:'+region, part, kind, question, docs, tokenizer, source_keys=(group,))
        if row:
            output.append(row)

    for (region,variable,source), readings in sorted(contrast.items()):
        if len(readings)<2:
            continue
        first=readings[0]
        alternative=next((option for option in reversed(readings) if option[0]!=first[0]),None)
        if not alternative:
            continue
        part,group=eligible[region]
        question=f'Theo {source}, {QUERIES[variable]} tại vùng đang xem là bao nhiêu?'
        pair=[example('gee-region:'+region,part,'grounded_contrast',question,docs,tokenizer,
                      source_keys=(group,)) for _,docs in (first,alternative)]
        if all(pair):
            pair_id=digest((region,variable,source))
            output.extend({**row,'pair_id':pair_id} for row in pair)

    for region, entries in anchors.items():
        if region not in eligible or len(entries)!=1:
            continue
        key, observed, url, table, pk, profile, scientific, latitude, longitude = entries[0]
        part, group = eligible[region]
        if scientific in excluded_names or memberships[scientific]!={part}:
            continue
        observed = observation_day(observed)
        name = profile[0] or profile[1]
        entity = table+':'+pk
        when = f'ngày {observed.isoformat()}' if observed else 'chưa rõ ngày quan sát'
        point = {'document_id': 'map:gbif:'+key, 'group': 'occurrence', 'gbif_occurrence_key': key,
                 'source_url': safe_source_url(url) or 'https://www.gbif.org/occurrence/'+key,
                 'content': f'{name} được ghi nhận tại điểm GBIF {key}, {when}.'}
        row = example(entity, part, 'grounded_occurrence', f'Điểm GBIF {key} ghi nhận {name} vào ngày nào?',
                      [point], tokenizer, source_keys=(group,'gbif:'+key,'species:'+scientific))
        if row:
            output.append(row)
        if latitude is not None and longitude is not None:
            lat,lon=float(latitude),float(longitude)
            periods=sorted((first,last) for (area,first,last) in by_period
                           if area==region and first.day==1 and 28<=(last-first).days<=31)
            for first,last in periods[:1]+periods[-1:]:
                question=f'Trong vùng khoanh tháng {first.month} năm {first.year} có bao nhiêu bản ghi {name}?'
                selection=AreaSelection(kind='area',south=lat-.005,north=lat+.005,west=lon-.005,east=lon+.005)
                local={'id':entity,'status':'found','common_name':name,'scientific_name':profile[1]}
                info,document,touched=load_map_context(selection,local,question)
                if (info['period_start'],info['period_end'])!=(first.isoformat(),last.isoformat()):
                    continue
                if any(touch not in eligible or eligible[touch]!=(part,group) for touch in touched):
                    continue
                document.update(source_url='https://www.gbif.org/occurrence/search',source_table='species_gbif_occurrence_matches')
                area_row=example(entity,part,'grounded_area_count',question,[document],tokenizer,
                                 source_keys=(group,'gbif:'+key,'species:'+scientific))
                if area_row and all(item['example_id']!=area_row['example_id'] for item in output):
                    output.append(area_row)
        for (area, first, last), measurements in sorted(by_period.items()):
            if area!=region or len(last_period[region])>=12:
                continue
            metrics = [measurement_record(item,'Vùng ghi nhận') for item in measurements
                       if item[1] in ('air_temperature_c','soil_water_0_7cm','ndvi')]
            metrics = [metric for metric in metrics if metric]
            if not metrics:
                continue
            requested = ' và '.join(QUERIES[metric['variable']] for metric in metrics)
            question = (f'{name} được ghi nhận ngày nào tại điểm GBIF {key}, và vùng liên kết có '
                        f'{requested} trong kỳ {first} đến trước {last} là bao nhiêu?')
            docs = measurement_evidence(metrics, 'point')+[point]
            row = example(entity, part, 'grounded_joint', question, docs, tokenizer,
                          source_keys=(group,'gbif:'+key,'species:'+scientific))
            if row:
                output.append(row)
                last_period[region].add((first,last))
    return output


def block_cross_partition(examples):
    roles = defaultdict(set)
    for row in examples:
        for key in row_keys(row):
            roles[key].add(row['partition'])
    return [row for row in examples if all(len(roles[key])==1 for key in row_keys(row))]


def row_keys(row):
    return (row['entity_id'], *row.get('source_keys', ()),
            *('evidence:'+re.sub(r'\s+', ' ', e['content'].casefold()).strip() for e in row['evidence']))


def balanced(examples, per_kind):
    groups = defaultdict(list)
    for row in examples:
        groups[row['kind']].append(row)
    result=[]
    for kind in sorted(groups):
        pool=sorted(groups[kind],key=lambda row:(row.get('pair_id',row['example_id']),row['example_id']))
        if kind=='grounded_contrast':
            pairs=defaultdict(list)
            for row in pool:
                pairs[row['pair_id']].append(row)
            pool=[row for pair in pairs.values() if len(pair)==2 for row in pair]
        result.extend(pool[:per_kind])
    return result


def plan(tokenizer, gee, replay):
    """Read and validate the proposed splits in memory before publishing any data."""
    spatial = spatial_roles(gee)
    frozen, reserved_regions, reserved_names = frozen_cases(tokenizer)
    blocked_groups = {spatial[key][1] for key in reserved_regions if key in spatial}
    examples = source_rows(spatial, blocked_groups, reserved_names, tokenizer)
    for part in ('train','validation'):
        replay_rows = []
        for row in rows(replay/f'{part}.jsonl'):
            if row['kind']!='paragraph_description' or row['entity_id'] in (*TURTLES,PLANT):
                continue
            fields = row['evidence'][0].get('identity_fields') or {}
            scientific = fields.get('scientific_name', '').casefold().strip()
            if not scientific or scientific in reserved_names:
                continue
            evidence = profile_documents(row['question'], [
                {**doc,'document_id':row['entity_id']+':'+doc['source_field'],'group':'species'} for doc in row['evidence']
            ], tokenizer)
            if len(evidence)<3:
                continue
            item = example(row['entity_id'], part, 'paragraph_description', row['question'], evidence, tokenizer,
                           source_keys=('species:'+scientific,))
            if item:
                replay_rows.append(item)
        examples.extend(balanced(replay_rows,192 if part=='train' else 20))

    reserved_keys = {key for row in frozen for key in row_keys(row)}
    clean = block_cross_partition([row for row in examples if not reserved_keys.intersection(row_keys(row))])+frozen
    splits={}
    for part in ('train','validation','postselection'):
        examples = [row for row in clean if row['partition']==part]
        if part!='postselection':
            descriptions=[row for row in examples if row['kind']=='paragraph_description']
            specific=[row for row in examples if row['kind']!='paragraph_description']
            examples = descriptions+balanced(specific,72 if part=='train' else 12)
            required={'grounded_environment','grounded_occurrence','grounded_joint'}
            if not required<={row['kind'] for row in examples} or not descriptions:
                raise ValueError('Insufficient independently split evidence in '+part)
        splits[part]=examples
    return splits, reserved_regions, blocked_groups


def prepare(output, tokenizer_path, gee, replay, resume):
    from tokenizers import Tokenizer
    from .quality import SFTPolicy
    from .sft_run import save
    from .sft_training import generation_validation

    manifests = verify(replay)
    if not manifests.get('training_ready') or manifests['inputs']['tokenizer_sha256']!=sha(tokenizer_path):
        raise ValueError('Expected verified paragraph replay with the same tokenizer')
    binding = {'tokenizer':sha(tokenizer_path), 'paragraph_manifest':sha(replay/'manifest.json'),
               'spatial_inputs':{part:sha(gee/part/'qa.jsonl') for part in ('train','validation','test')},
               'code':{name:sha(Path(__file__).with_name(name)) for name in
                       ('grounded_sft.py','grounded_answer.py','assistant_context.py','map_context.py','context.py','train.py')}}
    if (output/'manifest.json').is_file():
        manifest = verify(output)
        if not resume or binding!=manifest['inputs']:
            raise ValueError('Frozen output differs; use a new dataset path')
        return manifest
    output.mkdir(parents=True,exist_ok=True)
    request = output/'request.json'
    if request.exists() and (not resume or json.loads(request.read_text(encoding='utf-8'))!=binding):
        raise ValueError('Interrupted output belongs to another recipe')
    save(request,binding)
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    splits,reserved_regions,blocked_groups=plan(tokenizer,gee,replay)
    names=[]
    counts={}
    policy = SFTPolicy(learning_rate=8e-6,gradient_accumulation=2,max_epochs=2,eval_every=20,patience=3,
                       generation_budget=GENERATION_BUDGET,generation_validation_limit=80,min_paragraph_share=0.20)
    for part,examples in splits.items():
        filename = part+'.jsonl'
        write_jsonl(output/filename,examples)
        names.append(filename)
        counts[part] = dict(Counter(row['kind'] for row in examples))
    train, validation = reviewed_sft_splits(output/'train.jsonl',output/'validation.jsonl')
    if sum(row['kind']=='paragraph_description' for row in train)/len(train)<policy.min_paragraph_share:
        raise ValueError('Species retention examples underrepresented')
    selected, _ = generation_validation(validation,policy.generation_validation_limit)
    for _,row in selected:
        if len(tokenizer.encode(render_prompt(row['question'],row['evidence'],row['prompt_style'])).ids)+GENERATION_BUDGET>512:
            raise ValueError('Validation prompt too long')
    write_jsonl(output/'evaluation.jsonl',[row for _,row in selected])
    names.append('evaluation.jsonl')
    manifest = {'kind':KIND,'inputs':binding,'training_ready':True,'intended_parent_checkpoint_sha256':PARENT,
                'counts':counts,'files_sha256':{name:sha(output/name) for name in names},
                'training_policy':policy.to_dict(),'reserved_regions':sorted(reserved_regions),
                'reserved_spatial_groups':sorted(blocked_groups),'seven_cases_used_for_optimization':False,
                'source_verification':'read-only PostgreSQL VN and verified paragraph replay',
                'training_executed':False,'packaged':False}
    save(output/'manifest.json',manifest)
    return manifest


def main():
    from .data import load_db_env
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--tokenizer', type=Path, default=Path('artifacts/tokenizers/stac-tokenizer-v1.json'))
    parser.add_argument('--gee', type=Path, default=Path('datasets/gee-qa-v1'))
    parser.add_argument('--replay', type=Path, default=Path('datasets/stac-paragraph-sft-v2'))
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:
        parser.error('--execute required for dataset writes')
    load_db_env(args.env_file)
    result=prepare(args.output,args.tokenizer,args.gee,args.replay,args.resume)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
