"""Generate review-only QA candidates from explicit PostgreSQL Red List labels."""
from pathlib import Path
import json,os,tempfile
import psycopg
from psycopg import sql
from .data import settings,safe_source_url
from .corpus import entity_partition


def candidate(profile_id,scientific,category,criteria,year,url):
    if not profile_id or not isinstance(scientific,str) or not scientific.strip() or not isinstance(category,str) or category.strip().upper() not in {'EX','EW','CR','EN','VU','NT','LC','DD'} or not isinstance(url,str) or not url.startswith(('https://','http://')):
        return None
    url=safe_source_url(url)
    if not url:return None
    category=category.strip().upper();name=scientific.strip()
    source=f'Phân hạng trong hồ sơ Sách đỏ Việt Nam của {name}: {category}.'
    return {'entity_id':f'vnredlist:{profile_id}','question':f'Theo hồ sơ Sách đỏ Việt Nam, {name} được phân hạng gì?',
            'answer':f'Phân hạng trong hồ sơ: {category}. [1]',
            'evidence':[{'number':1,'content':source,'source_url':url,'source_table':'vnredlist_profiles',
                         'source_field':'redlist_category','profile_id':str(profile_id),'published_year':year,'criteria':criteria}],
            'approved':False,'human_reviewed':False,'reviewer':'',
            'review_note':'Candidate built from a structured label; verify taxon, date, meaning and source before approval.'}


def build_candidates(output):
    output=Path(output).resolve()
    if output.exists():raise FileExistsError('Output exists; choose a new directory')
    output.parent.mkdir(parents=True,exist_ok=True)
    dsn,schema=settings();counts={'train':0,'validation':0,'test':0,'excluded':0}
    with tempfile.TemporaryDirectory(prefix='.label-candidates-',dir=output.parent) as tmp:
        root=Path(tmp);handles={p:(root/(p+'.jsonl')).open('x',encoding='utf-8',newline='\n') for p in ('train','validation','test')}
        try:
            with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                query=sql.SQL('SELECT profile_id,scientific_name,redlist_category,redlist_criteria,published_year,page_url FROM {}.vnredlist_profiles WHERE redlist_category IS NOT NULL ORDER BY profile_id').format(sql.Identifier(schema))
                with conn.cursor(name='stac_label_candidates') as cur:
                    cur.execute(query)
                    while batch:=cur.fetchmany(128):
                        for record in batch:
                            row=candidate(*record)
                            if row is None:counts['excluded']+=1;continue
                            part=entity_partition('vnredlist_profiles',str(record[0]),record[1])
                            handles[part].write(json.dumps(row,ensure_ascii=False,default=str)+'\n');counts[part]+=1
        finally:
            for handle in handles.values():handle.close()
        os.replace(root,output)
    return {'status':'review_required','counts':counts,'output':str(output),'approved':False}
