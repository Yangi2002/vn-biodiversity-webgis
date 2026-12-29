"""Compare existing Red List QA candidates to PostgreSQL without modifying either."""
from collections import Counter,defaultdict
from pathlib import Path
import json
import psycopg
from psycopg import sql
from .data import settings
from .dataset import sha
from .labels import candidate
from .corpus import entity_partition


def audit_rows(partitions,profiles):
    counts=Counter();errors=Counter();examples=defaultdict(list);names=defaultdict(set)
    for part,records in partitions.items():
        for row in records:
            counts[part]+=1
            if row.get('approved') is True:counts['approved']+=1
            if row.get('human_reviewed') is True:counts['human_reviewed']+=1
            evidence=row.get('evidence') or []
            pk=str(evidence[0].get('profile_id')) if len(evidence)==1 and isinstance(evidence[0],dict) else ''
            profile=profiles.get(pk);reason=None
            if profile is None:reason='source_record_missing'
            else:
                expected=candidate(*profile)
                if expected is None:reason='source_record_not_admissible'
                elif any(row.get(k)!=expected[k] for k in ('entity_id','question','answer','evidence')):
                    reason='candidate_differs_from_current_source'
                elif entity_partition('vnredlist_profiles',pk,profile[1])!=part:
                    reason='partition_differs_from_policy'
                names[' '.join(str(profile[1] or '').casefold().split())].add(part)
            if reason:
                errors[reason]+=1
                if len(examples[reason])<5:examples[reason].append(row.get('entity_id','unknown'))
    overlaps=sum(1 for name,parts in names.items() if name and len(parts)>1)
    return {'counts':dict(counts),'issues':dict(errors),'issue_examples':dict(examples),
            'scientific_name_cross_partition_overlap':overlaps,
            'scope':'structured Red List label and matching fields only; not expert scientific verification',
            'human_review_required':True,'training_ready':False}


def audit_directory(directory):
    root=Path(directory);parts={}
    for part in ('train','validation','test'):
        with (root/(part+'.jsonl')).open(encoding='utf-8') as stream:
            parts[part]=[json.loads(line) for line in stream if line.strip()]
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        query=sql.SQL('SELECT profile_id,scientific_name,redlist_category,redlist_criteria,published_year,page_url FROM {}.vnredlist_profiles WHERE redlist_category IS NOT NULL').format(sql.Identifier(schema))
        profiles={str(row[0]):row for row in conn.execute(query).fetchall()}
    # JSON serialization normalizes date/year values just as candidate generation did.
    profiles={k:json.loads(json.dumps(v,ensure_ascii=False,default=str)) for k,v in profiles.items()}
    result=audit_rows(parts,profiles)
    result['files_sha256']={part:sha(root/(part+'.jsonl')) for part in parts}
    result['database_read_only']=True
    return result
