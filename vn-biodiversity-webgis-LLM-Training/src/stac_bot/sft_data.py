"""Source-linked SFT candidates, explicit review and frozen train/validation/test files."""
import argparse
from collections import Counter,defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import tempfile
import os
from .dataset import sha
from .train import rows,verify_dataset,encode_sft
from .data import safe_source_url

PARTS=('train','validation','test')
PARENT_SHA='9d5ca1ed3741efdb265874a8eeab16b3cb87b1788cd266b33d7949e1c59d8ea6'
FIELDS={
    'dac_diem_nhan_dang':('species','đặc điểm nhận dạng'),
    'sinh_hoc_sinh_thai':('habitat','sinh học và sinh thái'),
    'biological_ecology':('habitat','sinh học và sinh thái'),
    'habitat':('habitat','sinh cảnh'),
    'phan_bo':('distribution','phân bố'),
    'distribution_vietnam':('distribution','phân bố tại Việt Nam'),
    'threats':('conservation','mối đe dọa'),
    'bien_phap_bao_ve':('conservation','biện pháp bảo vệ'),
    'protection_measures':('conservation','biện pháp bảo vệ'),
    'da_dang_sinh_hoc':('protected_area','đa dạng sinh học'),
    'he_thuc_vat':('protected_area','hệ thực vật'),
    'he_dong_vat':('protected_area','hệ động vật'),
    'vegetation_cover':('protected_area','thảm thực vật'),
    'ecological_status':('protected_area','hiện trạng sinh thái'),
}


def key(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()


def draft(entity,part,kind,question,answer,evidence,group,origin):
    row={'entity_id':entity,'partition':part,'kind':kind,'question':question,'answer':answer,
         'evidence':evidence,'split_group':group,'origin':origin,
         'approved':False,'human_reviewed':False,'reviewer':'','should_abstain':False}
    row['example_id']='sft:'+key(row)
    return row


def text_candidate(record,part,tokenizer):
    field=record.get('field')
    if field not in FIELDS or not safe_source_url(record.get('source_url')):return None
    text=record.get('content','')
    if sha_text(text)!=record.get('content_sha256'):raise ValueError('Corpus record content hash mismatch')
    # Complete source sentences only. Long sentences are excluded, never cut midway.
    sentence=next((s.strip() for s in re.split(r'(?<=[.!?])\s+',text)
                   if s.strip().endswith(('.','!','?')) and 8<=len(tokenizer.encode(s.strip()).ids)<=80),None)
    if not sentence:return None
    name=record.get('scientific_name') or record.get('common_name')
    if not name:return None
    kind,label=FIELDS[field]
    entity=record['entity_id'];group='scientific:'+normal(record['scientific_name']) if record.get('scientific_name') else entity
    evidence=[{'number':1,'content':sentence,'source_url':safe_source_url(record['source_url']),
               'source_table':record['source_table'],'source_field':field,'source_entity_id':entity,
               'source_content_sha256':record['content_sha256']}]
    result=draft(entity,part,kind,f'Theo đoạn nguồn, thông tin nào về {label} của {name} được nêu?',sentence+' [1]',evidence,group,'corpus_exact_sentence')
    result['subject']=name
    return result


def sha_text(text):return hashlib.sha256(text.encode()).hexdigest()
def normal(text):return ' '.join(str(text).casefold().split())


def spatial_roles(gee):
    roles={};groups={}
    for part in PARTS:
        for r in rows(Path(gee)/part/'qa.jsonl'):
            region=r.get('region_key');group=r.get('spatial_group')
            if not region or not group:raise ValueError('GEE QA lacks frozen spatial split')
            if region in roles and roles[region]!=part:raise ValueError('GEE region crosses partitions')
            if group in groups and groups[group]!=part:raise ValueError('GEE spatial group crosses partitions')
            roles[region]=part;groups[group]=part
    return roles,groups


def gee_candidates(gee):
    """Use old QA only for spatial membership; numeric evidence is re-read from VN DB."""
    import psycopg
    from psycopg import sql
    from .data import settings
    roles,_=spatial_roles(gee);dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        query=sql.SQL("SELECT e.region_key,e.run_id,e.evidence_id,e.source_id,e.variable,e.value,e.unit,e.availability,e.missing_reason,e.spatial_support,e.period_start,e.period_end,e.static_reference,e.reference_start,e.reference_end,e.catalog_url FROM {}.gee_environmental_values e JOIN {}.gee_regions r ON r.region_key=e.region_key JOIN {}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256 WHERE b.country_code='VN' ORDER BY e.region_key,e.run_id,e.evidence_id,e.variable").format(*[sql.Identifier(schema)]*3)
        for values in conn.execute(query):
            region,run,eid,source,var,value,unit,availability,missing,support,start,end,static,refstart,refend,url=values
            if region not in roles or not safe_source_url(url):continue
            text=f'Vùng {region}; {source}, {var}: {value} {unit}; trạng thái {availability}; lý do thiếu {missing}; phạm vi lấy mẫu {support}; kỳ {start}–{end}; tham chiếu tĩnh {static}, {refstart}–{refend}.'
            question=f'Theo nguồn, {var} tại vùng {region}, kỳ {start}–{end} có giá trị và trạng thái gì?'
            answer=f'{var}: {value} {unit}; trạng thái {availability}. [1]' if value is not None and str(availability).startswith('available') else f'Nguồn ghi trạng thái {availability}; không được xem giá trị thiếu là 0. [1]'
            if static:answer+=' Đây là dữ liệu tham chiếu tĩnh, không phải quan trắc kỳ đang hỏi.'
            ev={'number':1,'content':text,'source_url':safe_source_url(url),'source_table':'gee_environmental_values',
                'run_id':str(run),'evidence_id':str(eid),'region_key':region,'variable':var,'source_record_sha256':key(values)}
            yield draft('gee-region:'+region,roles[region],'gee_value' if value is not None and str(availability).startswith('available') else 'gee_missing',question,answer,[ev],'gee-region:'+region,'postgres_vn_gee')


def bindings(corpus,labels,gee,tokenizer):
    paths=[Path(corpus)/'manifest.json',Path(tokenizer)]
    paths += [Path(labels)/(p+'.jsonl') for p in PARTS]
    paths += [Path(gee)/p/'qa.jsonl' for p in PARTS]
    return {str(p.resolve()):sha(p) for p in paths}|{'builder':sha(__file__)}


def verify(output):
    root=Path(output);m=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in m['files_sha256'].items():
        if Path(name).name!=name or sha(root/name)!=digest:raise ValueError('Frozen dataset file changed: '+name)
    return m


def write_jsonl(path,items):
    with path.open('w',encoding='utf-8',newline='\n') as f:
        for row in items:f.write(json.dumps(row,ensure_ascii=False,default=str)+'\n')


def build(corpus,labels,gee,tokenizer,output,resume=False):
    from tokenizers import Tokenizer
    from .qa_audit import audit_directory
    verify_dataset(corpus);bound=bindings(corpus,labels,gee,tokenizer);output=Path(output).resolve()
    if output.exists():
        if not resume:raise FileExistsError('Output exists; use --resume')
        m=verify(output)
        if m['inputs']!=bound:raise ValueError('Inputs or builder changed; use a new output')
        return {'status':'resumed_verified','manifest':m}
    audit=audit_directory(labels)
    if audit['issues'] or audit['scientific_name_cross_partition_overlap']:raise ValueError('Red List source audit failed')
    tok=Tokenizer.from_file(str(tokenizer));candidates=[];excluded=Counter()
    for part in PARTS:
        for record in rows(Path(corpus)/(part+'.jsonl')):
            row=text_candidate(record,part,tok)
            if row:candidates.append(row)
            else:excluded['not_admitted_text']+=1
        for record in rows(Path(labels)/(part+'.jsonl')):
            subject=re.fullmatch(r'Theo hồ sơ Sách đỏ Việt Nam, (.+) được phân hạng gì\?',record['question'])
            if not subject:excluded['unrecognized_label_question']+=1;continue
            candidates.append(draft(record['entity_id'],part,'redlist',record['question'],record['answer'],record['evidence'],'scientific:'+normal(subject[1]),'audited_postgres_label'))
    candidates.extend(gee_candidates(gee))
    by_subject=defaultdict(dict)
    for row in candidates:
        if row['kind'] in {'habitat','distribution','conservation','species'}:
            by_subject[(row['partition'],row['entity_id'])].setdefault(row['kind'],row)
    for (part,entity),kinds in sorted(by_subject.items()):
        if 'habitat' not in kinds:continue
        other=kinds.get('distribution') or kinds.get('conservation')
        if not other:continue
        first=kinds['habitat'];second=other
        ev=[{**first['evidence'][0],'number':1},{**second['evidence'][0],'number':2}]
        answer=first['evidence'][0]['content']+' [1] '+second['evidence'][0]['content']+' [2]'
        topic='phân bố' if other['kind']=='distribution' else 'bảo tồn'
        question=f'Theo hai đoạn nguồn, {first.get("subject",entity)} có thông tin sinh thái và {topic} gì?'
        candidates.append(draft(entity,part,'multi_source',question,answer,ev,first['split_group'],'same_subject_exact_source_pair'))
    support=defaultdict(set)
    for row in candidates:
        for e in row['evidence']:support[sha_text(normal(e['content']))].add(row['partition'])
    kept=[];seen=set();group_roles=defaultdict(set)
    for row in candidates:
        if any(len(support[sha_text(normal(e['content']))])>1 for e in row['evidence']):excluded['cross_partition_evidence']+=1;continue
        if len(tok.encode(' '+row['answer']).ids)+1>96:excluded['answer_budget']+=1;continue
        try:encode_sft({**row,'approved':True,'human_reviewed':True,'reviewer':'budget-check-only'},tok,512)
        except ValueError:excluded['context_overflow']+=1;continue
        identity=key([row['partition'],row['question'],row['answer'],row['evidence']])
        if identity in seen:excluded['duplicate']+=1;continue
        seen.add(identity);group_roles[row['split_group']].add(row['partition']);kept.append(row)
    if any(len(v)>1 for v in group_roles.values()):raise ValueError('Subject crosses partitions')
    # Explicit empty-evidence exercises, distinct from rejected or missing data.
    originals=list(kept);refusal_subjects=set();refusal_counts=Counter();original_counts=Counter(r['partition'] for r in originals)
    for r in sorted(originals,key=lambda r:key([r['split_group'],r['example_id']])):
        if refusal_counts[r['partition']]>=max(1,(original_counts[r['partition']]+9)//10):continue
        if r['split_group'] in refusal_subjects:continue
        refusal_subjects.add(r['split_group'])
        q='Chưa có nguồn được cung cấp cho yêu cầu này. Có thể xác nhận thông tin về '+r['entity_id']+' không?'
        exercise=draft(r['entity_id'],r['partition'],'intentional_refusal',q,'Không đủ bằng chứng để trả lời.',[],r['split_group'],'explicit_empty_evidence_exercise')
        exercise['should_abstain']=True
        try:encode_sft({**exercise,'approved':True,'human_reviewed':True,'reviewer':'budget-check-only'},tok,512)
        except ValueError:excluded['refusal_context_overflow']+=1;continue
        kept.append(exercise);refusal_counts[r['partition']]+=1
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.sft-',dir=output.parent) as tmp:
        root=Path(tmp)
        for part in PARTS:
            write_jsonl(root/(part+'.jsonl'),[r for r in kept if r['partition']==part])
            write_jsonl(root/('refusal-'+part+'.jsonl'),[r for r in kept if r['partition']==part and r['should_abstain']])
        with (root/'review.csv').open('w',encoding='utf-8-sig',newline='') as f:
            fields=['example_id','partition','kind','question','answer','evidence','decision','reviewer']
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            for r in kept:w.writerow({**{k:r[k] for k in fields[:5]},'evidence':json.dumps(r['evidence'],ensure_ascii=False),'decision':'','reviewer':''})
        m={'kind':'stac-sft-candidates-v1','inputs':bound,'counts':dict(Counter(r['partition'] for r in kept)),
           'kinds':dict(Counter(r['kind'] for r in kept)),'excluded':dict(excluded),'human_reviewed':False,'training_ready':False,
           'files_sha256':{name:sha(root/name) for p in PARTS for name in (p+'.jsonl','refusal-'+p+'.jsonl')},'intended_parent_checkpoint_sha256':PARENT_SHA,
           'limitations':['Exact source extraction is not expert review.','GEE spatial split is inherited; broader autocorrelation is not ruled out.','Pretraining validation/test entities remain internal holdouts, not a new external benchmark.']}
        (root/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(root,output)
    return {'status':'review_required','output':str(output),'manifest':m}


def finalize(source,tokenizer,output,resume=False):
    from tokenizers import Tokenizer
    from .train import reviewed_sft_splits
    root=Path(source);m=verify(root);tok=Tokenizer.from_file(str(tokenizer));output=Path(output).resolve()
    if sha(tokenizer)!=m['inputs'].get(str(Path(tokenizer).resolve())):raise ValueError('Tokenizer changed')
    request={'candidate_manifest':sha(root/'manifest.json'),'review':sha(root/'review.csv'),'tokenizer':sha(tokenizer)}
    if output.exists():
        if not resume:raise FileExistsError('Output exists')
        old=verify(output)
        if old['inputs']!=request:raise ValueError('Review changed; use a new output')
        return {'status':'resumed_verified','manifest':old}
    all_rows={r['example_id']:r for p in PARTS for r in rows(root/(p+'.jsonl'))};approved={p:[] for p in PARTS};seen=set()
    source_audit={};source_receipt=None
    if (root/'source-review.json').is_file():
        source_receipt=json.loads((root/'source-review.json').read_text(encoding='utf-8'))
        if source_receipt['candidate_manifest_sha256']!=sha(root/'manifest.json') or source_receipt['review_sha256']!=sha(root/'review.csv') or source_receipt['audit_sha256']!=sha(root/'source-review.jsonl'):
            raise ValueError('Source verification receipt mismatch')
        source_audit={r['example_id']:r for r in rows(root/'source-review.jsonl')}
    with (root/'review.csv').open(encoding='utf-8-sig',newline='') as f:
        for decision in csv.DictReader(f):
            eid=decision['example_id']
            if eid not in all_rows or eid in seen:raise ValueError('Unknown or duplicate review ID')
            seen.add(eid);r=all_rows[eid]
            if any(decision[k]!=str(r[k]) for k in ('partition','kind','question','answer')) or json.loads(decision['evidence'])!=r['evidence']:
                raise ValueError('Frozen QA edited; correct source/build rather than silently changing a label')
            choice=decision['decision'].strip().lower()
            if choice not in {'','approve','reject'}:raise ValueError('decision must be approve, reject or blank')
            if choice!='approve':continue
            reviewer=decision['reviewer'].strip()
            method=decision.get('review_method','').strip()
            if method=='source_verification':
                entry=source_audit.get(eid)
                if not entry or entry['decision']!='approve' or entry['candidate_sha256']!=key(r):raise ValueError('Source approval lacks matching audit')
                item={**r,'approved':True,'human_reviewed':False,'reviewer':'','review_method':method,'source_verified':True,
                      'source_attribution':entry['source_attribution'],
                      'source_review':{'audit_sha256':source_receipt['audit_sha256'],'example_id':eid,'reason':entry['reason']}}
            else:
                if not reviewer:raise ValueError('Approval requires reviewer')
                item={**r,'approved':True,'human_reviewed':True,'reviewer':reviewer,'review_method':'human'}
            encode_sft(item,tok,512);approved[r['partition']].append(item)
    if seen!=set(all_rows):raise ValueError('Review rows missing')
    if not approved['train'] or not approved['validation']:raise ValueError('Approve examples for both train and validation first')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.sft-final-',dir=output.parent) as tmp:
        stage=Path(tmp)
        for part in PARTS:
            write_jsonl(stage/(part+'.jsonl'),approved[part])
            write_jsonl(stage/('refusal-'+part+'.jsonl'),[r for r in approved[part] if r['should_abstain']])
        reviewed_sft_splits(stage/'train.jsonl',stage/'validation.jsonl')
        meta={'kind':'stac-reviewed-sft-v1','inputs':request,'counts':{p:len(approved[p]) for p in PARTS},
              'files_sha256':{name:sha(stage/name) for p in PARTS for name in (p+'.jsonl','refusal-'+p+'.jsonl')},'training_ready':True,
              'intended_parent_checkpoint_sha256':m['intended_parent_checkpoint_sha256'],
              'kinds':dict(Counter(r['kind'] for part in PARTS for r in approved[part])),
              'approval_basis':'recorded human review or traceable literal source verification; not an independent ecological certification',
              'human_reviewed_counts':dict(Counter(str(r['human_reviewed']) for part in PARTS for r in approved[part]))}
        (stage/'manifest.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(stage,output)
    return {'status':'reviewed_sft_ready','manifest':meta}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['build','verify','finalize'])
    p.add_argument('--corpus');p.add_argument('--labels');p.add_argument('--gee');p.add_argument('--tokenizer')
    p.add_argument('--source');p.add_argument('--output',required=True);p.add_argument('--env-file')
    p.add_argument('--resume',action='store_true');p.add_argument('--execute',action='store_true');a=p.parse_args()
    if a.env_file:
        from .data import load_db_env
        load_db_env(a.env_file)
    if a.action=='verify':result=verify(a.output)
    else:
        if not a.execute:p.error('--execute is required')
        if a.action=='build':
            if not all((a.corpus,a.labels,a.gee,a.tokenizer)):p.error('build requires --corpus --labels --gee --tokenizer')
            result=build(a.corpus,a.labels,a.gee,a.tokenizer,a.output,a.resume)
        else:
            if not a.source or not a.tokenizer:p.error('finalize requires --source --tokenizer')
            result=finalize(a.source,a.tokenizer,a.output,a.resume)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
