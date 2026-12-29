"""Verify literal QA against source records and write decisions with source attribution."""
from collections import Counter
import csv,json,os,re,tempfile
from pathlib import Path
import psycopg
from psycopg import sql
from .data import settings,safe_source_url
from .dataset import sha
from .train import rows,encode_sft
from .sft_data import verify,key,normal,text_candidate,FIELDS,gee_candidates
from .corpus import stream_species,stream_references
from .labels import candidate

ATTR_FIELDS=('source_name','source_author','source_assessor','source_contributors','source_identifier','source_organization','source_attribution_note')


def valid_person(value):
    text=' '.join(str(value or '').split())
    if normal(text) in {'năm công bố','tác giả','người đánh giá','none','null','không rõ'}:return ''
    return text


def load_sources(gee):
    dsn,schema=settings();live={};attrs={};labels={}
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        for stream in (stream_species,stream_references):
            for row in stream(connection=conn):live[(row['entity_id'],row['field'])]=row
        query=sql.SQL('SELECT profile_id,scientific_name,redlist_category,redlist_criteria,published_year,page_url,assessor,contributors FROM {}.vnredlist_profiles').format(sql.Identifier(schema))
        for row in conn.execute(query):
            pk=str(row[0]);labels[pk]=candidate(*row[:6]);attrs['vnredlist_profiles:'+pk]={'source_name':'Sách đỏ Việt Nam','source_assessor':valid_person(row[6]),'source_contributors':valid_person(row[7])}
            attrs['vnredlist:'+pk]=attrs['vnredlist_profiles:'+pk]
        for pk,author,source in conn.execute(sql.SQL('SELECT park_id,author,source FROM {}.national_parks_vn').format(sql.Identifier(schema))):
            attrs['national_parks_vn:'+str(pk)]={'source_name':str(source or 'national_parks_vn'),'source_author':valid_person(author)}
        for pk,agency,pub in conn.execute(sql.SQL('SELECT ecosystem_id,implementing_agency,publication_source FROM {}.nature_reserve_ecosystems').format(sql.Identifier(schema))):
            attrs['nature_reserve_ecosystems:'+str(pk)]={'source_name':'nature_reserve_ecosystems','source_organization':valid_person(agency),'source_attribution_note':str(pub or '')}
        for pk,identifier in conn.execute(sql.SQL('SELECT species_id,xac_dinh_boi FROM {}.fungi_db_vn').format(sql.Identifier(schema))):
            attrs['fungi_db_vn:'+str(pk)]={'source_name':'fungi_db_vn','source_identifier':valid_person(identifier)}
    current_gee={}
    for r in gee_candidates(gee):
        e=r['evidence'][0];current_gee[(e['run_id'],e['evidence_id'],e['variable'])]=r
    return live,attrs,labels,current_gee


def check_row(row,live,labels,current_gee,tok,known_names=None):
    """Approve source-reading only, not independent ecological truth."""
    try:encode_sft({**row,'approved':True,'human_reviewed':True,'reviewer':'validation-only'},tok,512)
    except ValueError:return 'reject','invalid_context_or_citation'
    if len(tok.encode(' '+row['answer']).ids)+1>96:return 'reject','answer_budget'
    origin=row.get('origin');ev=row.get('evidence',[])
    if origin=='explicit_empty_evidence_exercise':
        ok=row.get('should_abstain') is True and not ev and row['answer']=='Không đủ bằng chứng để trả lời.' and row['question'].startswith('Chưa có nguồn được cung cấp')
        return ('approve','intentional_empty_evidence') if ok else ('reject','invalid_refusal')
    if origin=='audited_postgres_label':
        if len(ev)!=1:return 'reject','label_source_count'
        expected=labels.get(str(ev[0].get('profile_id')))
        if not expected:return 'reject','label_source_not_admissible'
        for name in ('entity_id','question','answer','evidence'):
            if row.get(name)!=json.loads(json.dumps(expected.get(name),ensure_ascii=False,default=str)):
                return 'reject','label_changed_or_misaligned'
        return 'approve','structured_label_exact_match'
    if origin=='postgres_vn_gee':
        if len(ev)!=1:return 'reject','gee_source_count'
        e=ev[0];expected=current_gee.get((e.get('run_id'),e.get('evidence_id'),e.get('variable')))
        if not expected:return 'reject','gee_source_missing'
        if any(row.get(k)!=expected[k] for k in ('entity_id','partition','question','answer','evidence')):
            return 'reject','gee_changed_or_misaligned'
        return 'approve','vn_gee_record_exact_match'
    if origin not in {'corpus_exact_sentence','same_subject_exact_source_pair'}:return '','unsupported_task_needs_review'
    required=1 if origin=='corpus_exact_sentence' else 2
    if len(ev)!=required:return 'reject','text_source_count'
    source_records=[];ambiguous_subject=False
    for i,e in enumerate(ev,1):
        if e.get('number')!=i or e.get('source_entity_id')!=row['entity_id']:return 'reject','wrong_subject_or_number'
        record=live.get((e['source_entity_id'],e.get('source_field')))
        if record is None:return 'reject','source_field_missing'
        if record['content_sha256']!=e.get('source_content_sha256'):return 'reject','source_content_changed'
        if record['source_url']!=safe_source_url(e.get('source_url')):return 'reject','source_url_changed'
        if e.get('content') not in record['content']:return 'reject','excerpt_not_in_source'
        if record['entity_id']!=row['entity_id']:return 'reject','wrong_subject'
        own=normal(' '.join(str(record.get('scientific_name') or '').split()[:2]))
        mentioned={normal(n) for n in re.findall(r'\b[A-Z][a-z]{2,} [a-z]{2,}\b',e['content'])}
        other=(mentioned & (known_names or set()))-{own}
        if other and own not in normal(e['content']) and normal(record.get('common_name') or '__absent__') not in normal(e['content']):
            if not re.search(r'giống|khác|lớn hơn|nhỏ hơn|so với|phân biệt|tương tự',e['content'],re.I):
                ambiguous_subject=True
        source_records.append(record)
    expected_answer=' '.join(e['content']+f' [{i}]' for i,e in enumerate(ev,1))
    if row['answer']!=expected_answer:return 'reject','answer_not_exact_excerpts'
    if ambiguous_subject:return '','taxonomic_name_or_subject_requires_review'
    if required==1:
        expected=text_candidate(source_records[0],row['partition'],tok)
        if not expected or row['question']!=expected['question']:return 'reject','question_field_mismatch'
    else:
        if source_records[0].get('scientific_name')!=source_records[1].get('scientific_name'):return 'reject','different_scientific_names'
        if FIELDS.get(source_records[0]['field'],('',''))[0]!='habitat':return 'reject','multisource_first_not_habitat'
        kind=FIELDS.get(source_records[1]['field'],('',''))[0]
        if kind not in {'distribution','conservation'}:return 'reject','multisource_second_wrong_field'
        subject=source_records[0].get('scientific_name') or source_records[0].get('common_name')
        topic='phân bố' if kind=='distribution' else 'bảo tồn'
        if row['question']!=f'Theo hai đoạn nguồn, {subject} có thông tin sinh thái và {topic} gì?':return 'reject','multisource_question_mismatch'
    # Obvious tourism-only material is not accepted as ecological training data.
    content=' '.join(e['content'] for e in ev).casefold()
    if any(w in content for w in ('vé vào','khách sạn','giá vé','đặt phòng')) and not any(w in content for w in ('loài','sinh thái','sinh cảnh','thực vật','động vật')):
        return 'reject','tourism_content'
    return 'approve','literal_excerpts_from_same_source_subject'


def run(source,gee,tokenizer,resume=False,revise=False):
    from tokenizers import Tokenizer
    root=Path(source).resolve();manifest=verify(root);tok=Tokenizer.from_file(str(tokenizer))
    # Protect the exact corpus and tokenizer that produced the candidates.
    for path,digest in manifest['inputs'].items():
        if path=='builder':continue
        if not Path(path).is_file() or sha(path)!=digest:raise ValueError('Bound input changed: '+path)
    csv_path=root/'review.csv';receipt=root/'source-review.json';audit_path=root/'source-review.jsonl'
    previous=None
    if receipt.exists():
        previous=json.loads(receipt.read_text(encoding='utf-8'))
        intact=previous['review_sha256']==sha(csv_path) and previous['audit_sha256']==sha(audit_path) and previous['candidate_manifest_sha256']==sha(root/'manifest.json')
        if resume and intact and not revise:return {'status':'review_resume_verified',**previous}
        if not revise or not intact:raise FileExistsError('Review already exists or changed; do not overwrite decisions')
    live,attrs,labels,current_gee=load_sources(gee)
    known_names={normal(' '.join(str(r.get('scientific_name') or '').split()[:2])) for r in live.values() if r.get('scientific_name')}
    candidates={r['example_id']:r for p in ('train','validation','test') for r in rows(root/(p+'.jsonl'))}
    with csv_path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f);fields=list(reader.fieldnames);decisions=list(reader)
    if len(decisions)!=len(candidates) or len({d['example_id'] for d in decisions})!=len(candidates):raise ValueError('Review rows missing or duplicate')
    audit=[];counts=Counter();reasons=Counter();seen=set()
    for d in decisions:
        eid=d['example_id'];r=candidates[eid];seen.add(eid)
        if any(d[k]!=r[k] for k in ('question','answer','partition','kind')) or json.loads(d['evidence'])!=r['evidence']:
            raise ValueError('Review QA was edited: '+eid)
        if d.get('reviewer','').strip() or (d.get('decision','').strip() and (not revise or d.get('review_method')!='source_verification')):
            raise ValueError('Existing decisions require explicit reconciliation, not overwrite')
        verdict,reason=check_row(r,live,labels,current_gee,tok,known_names)
        attribution={field:'' for field in ATTR_FIELDS}
        if r.get('origin')!='explicit_empty_evidence_exercise':
            attribution['source_name']='; '.join(sorted({str(e.get('source_table','')) for e in r['evidence']}))
            attribution.update(attrs.get(r['entity_id'],{}))
            if r.get('origin')=='postgres_vn_gee':attribution['source_name']='Google Earth Engine / '+str(current_gee[(r['evidence'][0]['run_id'],r['evidence'][0]['evidence_id'],r['evidence'][0]['variable'])]['evidence'][0]['content'].split(';')[1].split(',')[0].strip())
        d.update(attribution);d.update(decision=verdict,reviewer='',review_method='source_verification',review_reason=reason)
        audit.append({'example_id':eid,'decision':verdict,'reason':reason,'review_method':'source_verification',
                      'source_verified':verdict=='approve','human_reviewed':False,'source_attribution':attribution,
                      'candidate_sha256':key(r)})
        counts[verdict or 'pending']+=1;reasons[reason]+=1
    for name in (*ATTR_FIELDS,'review_method','review_reason'):
        if name not in fields:fields.append(name)
    backup=root/('review-before-source-check-'+previous['audit_sha256'][:12]+'.csv' if previous else 'review-before-source-check.csv')
    if backup.exists():raise FileExistsError('Backup exists; inspect prior incomplete review before proceeding')
    import shutil
    shutil.copy2(csv_path,backup)
    if previous:
        shutil.copy2(audit_path,root/('source-review-before-'+previous['audit_sha256'][:12]+'.jsonl'))
        shutil.copy2(receipt,root/('source-review-before-'+previous['audit_sha256'][:12]+'.json'))
    for path,write in ((audit_path,lambda f:[f.write(json.dumps(r,ensure_ascii=False)+'\n') for r in audit]),):
        with tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=root,delete=False) as f:
            temporary=Path(f.name);write(f)
        os.replace(temporary,path)
    with tempfile.NamedTemporaryFile('w',encoding='utf-8-sig',newline='',dir=root,delete=False) as f:
        temp=Path(f.name);writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(decisions)
    os.replace(temp,csv_path)
    result={'candidate_manifest_sha256':sha(root/'manifest.json'),'review_sha256':sha(csv_path),'audit_sha256':sha(audit_path),
            'counts':dict(counts),'reasons':dict(reasons),'human_reviewed':False,
            'scope':'source correspondence and literal reading; no independent scientific assessment',
            'reviewer':'','source_attribution_roles':'authors, assessors and identifiers are not QA reviewers',
            'review_code_sha256':sha(__file__),'previous_audit_sha256':previous['audit_sha256'] if previous else None}
    receipt.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'status':'source_review_written',**result}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',required=True);p.add_argument('--gee',required=True)
    p.add_argument('--tokenizer',required=True);p.add_argument('--env-file',required=True);p.add_argument('--resume',action='store_true');p.add_argument('--execute',action='store_true')
    p.add_argument('--revise',action='store_true',help='Revise only intact prior source-verification decisions; preserve history')
    a=p.parse_args()
    if not a.execute:p.error('--execute required')
    from .data import load_db_env
    load_db_env(a.env_file)
    print(json.dumps(run(a.source,a.gee,a.tokenizer,a.resume,a.revise),ensure_ascii=False,indent=2))
