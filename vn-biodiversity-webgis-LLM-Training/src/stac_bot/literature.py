"""DOI-indexed literature for RAG, with distinct metadata, abstract and open body records."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qs,urlsplit

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .data import load_db_env, safe_source_url, settings
from .dataset import sha
from .provider_evidence import doi_key


_DDL=(
    '''CREATE TABLE IF NOT EXISTS {s}.assistant_literature_articles (
        doi text PRIMARY KEY, title text NOT NULL, publication_year text, journal text,
        metadata jsonb NOT NULL, manifest_sha256 text NOT NULL, retrieved_at timestamptz NOT NULL
    )''',
    '''CREATE TABLE IF NOT EXISTS {s}.assistant_literature_species (
        doi text NOT NULL REFERENCES {s}.assistant_literature_articles(doi),
        entity_id text NOT NULL, scientific_name text NOT NULL, PRIMARY KEY(doi,entity_id)
    )''',
    '''CREATE INDEX IF NOT EXISTS idx_assistant_literature_species_entity
        ON {s}.assistant_literature_species (entity_id,doi)''',
    '''CREATE TABLE IF NOT EXISTS {s}.assistant_literature_sections (
        doi text NOT NULL REFERENCES {s}.assistant_literature_articles(doi),
        kind text NOT NULL CHECK (kind IN ('abstract','open_fulltext')),
        ordinal integer NOT NULL CHECK (ordinal>=0), heading text NOT NULL, content text NOT NULL,
        source_name text NOT NULL, source_url text NOT NULL, license_url text,
        PRIMARY KEY(doi,kind,ordinal)
    )''',
)


def _available(conn,schema):
    return conn.execute('SELECT to_regclass(%s)',(schema+'.assistant_literature_articles',)).fetchone()[0] is not None


def _species(conn,schema,scientific):
    from .retrieval import SPECIES_TABLES
    candidates=[]
    for table in SPECIES_TABLES:
        query=sql.SQL('SELECT species_id FROM {}.{} WHERE lower(trim(ten_latin))=lower(%s) LIMIT 2')
        candidates.extend(f'species:{table}:{key}' for key, in conn.execute(
            query.format(sql.Identifier(schema),sql.Identifier(table)),(scientific,)))
    if len(candidates)!=1:
        raise ValueError(f'Expected one local species ID for {scientific}, found {len(candidates)}')
    return candidates[0]


def _section_rows(article):
    from .literature_collect import OPEN_LICENSE
    abstract=article.get('abstract')
    if abstract and abstract.get('text'):
        url=safe_source_url(abstract.get('source_url'))
        if not url or abstract.get('provider') not in ('Europe PMC','Crossref'):
            raise ValueError('Abstract provenance is missing')
        yield ('abstract',0,'Abstract',abstract['text'],abstract['provider'],url,None)
    full=article.get('open_fulltext')
    if full:
        license_url=full.get('license_url','')
        url=safe_source_url(full.get('source_url'))
        provider=full.get('provider')
        valid_europe=bool(provider=='Europe PMC' and url and re.fullmatch(
            r'https://www\.ebi\.ac\.uk/europepmc/webservices/rest/PMC\d+/fullTextXML',url))
        pmcid=article.get('pmcid','')
        parsed=urlsplit(url or '')
        valid_oai=(provider=='PubMed Central' and parsed.scheme=='https' and parsed.netloc=='pmc.ncbi.nlm.nih.gov'
                   and parsed.path=='/api/oai/v1/mh/' and isinstance(pmcid,str) and re.fullmatch(r'PMC\d+',pmcid)
                   and parse_qs(parsed.query)=={'verb':['GetRecord'],'metadataPrefix':['pmc'],
                                                'identifier':['oai:pubmedcentral.nih.gov:'+pmcid[3:]]})
        if not OPEN_LICENSE.fullmatch(license_url) or not (valid_europe or valid_oai):
            raise ValueError('Open full-text provenance is not verified')
        if not full.get('sections'):
            raise ValueError('Open full text is empty')
        for ordinal,section in enumerate(full['sections']):
            yield ('open_fulltext',ordinal,section['heading'],section['text'],provider,url,license_url)


def import_snapshot(path):
    snapshot=json.loads(path.read_text(encoding='utf-8'))
    if snapshot.get('kind')!='stac-literature-journal-v1' or len(snapshot.get('articles',[]))!=18:
        raise ValueError('Expected a snapshot of the 18 audited journal articles')
    articles=snapshot['articles']
    if len({article['doi'] for article in articles})!=18 or any(
        doi_key(article['doi'])!=article['doi'] or not article['title'] or not article['subjects'] for article in articles
    ):
        raise ValueError('Duplicate DOI or missing title/subject in snapshot')
    sections={article['doi']:list(_section_rows(article)) for article in articles}
    dsn,schema=settings()
    ident=sql.Identifier(schema)
    manifest=sha(path)
    with psycopg.connect(dsn,connect_timeout=5) as conn:
        conn.execute("SET LOCAL statement_timeout='30s'")
        subjects={name:_species(conn,schema,name) for name in sorted({s for article in articles for s in article['subjects']})}
        # Validate all rows and exact local identities before creating tables or writing content.
        for statement in _DDL:
            conn.execute(sql.SQL(statement).format(s=ident))
        for article in articles:
            doi=article['doi']
            metadata={k:article[k] for k in ('authors','publisher','providers','pmid','pmcid','fulltext_status') if k in article}
            metadata['has_abstract']=any(row[0]=='abstract' for row in sections[doi])
            metadata['has_open_fulltext']=any(row[0]=='open_fulltext' for row in sections[doi])
            conn.execute(sql.SQL('''
                INSERT INTO {s}.assistant_literature_articles
                    (doi,title,publication_year,journal,metadata,manifest_sha256,retrieved_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (doi) DO NOTHING
            ''').format(s=ident),(doi,article['title'],article.get('publication_year'),article.get('journal'),
                                 Jsonb(metadata),manifest,snapshot['created_utc']))
            for subject in article['subjects']:
                conn.execute(sql.SQL('''
                    INSERT INTO {s}.assistant_literature_species (doi,entity_id,scientific_name)
                    VALUES (%s,%s,%s) ON CONFLICT (doi,entity_id) DO NOTHING
                ''').format(s=ident),(doi,subjects[subject],subject))
            for section in sections[doi]:
                conn.execute(sql.SQL('''
                    INSERT INTO {s}.assistant_literature_sections
                        (doi,kind,ordinal,heading,content,source_name,source_url,license_url)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (doi,kind,ordinal) DO NOTHING
                ''').format(s=ident),(doi,*section))
        lookup=conn.execute(sql.SQL('''
            SELECT a.doi, count(DISTINCT CASE WHEN b.kind='abstract' THEN b.ordinal END),
                   count(DISTINCT CASE WHEN b.kind='open_fulltext' THEN b.ordinal END)
            FROM {s}.assistant_literature_articles a LEFT JOIN {s}.assistant_literature_sections b USING(doi)
            WHERE a.doi=ANY(%s) GROUP BY a.doi ORDER BY a.doi
        ''').format(s=ident),([article['doi'] for article in articles],)).fetchall()
        if len(lookup)!=18 or any(
            sum(row[0]=='abstract' for row in sections[doi])!=abstracts or
            sum(row[0]=='open_fulltext' for row in sections[doi])!=full for doi,abstracts,full in lookup
        ):
            raise ValueError('PostgreSQL did not retain the exact section counts in the audited snapshot')
    return {'metadata_articles':len(lookup),'articles_with_abstract':sum(bool(a) for _,a,_ in lookup),
            'articles_with_open_fulltext':sum(bool(f) for _,_,f in lookup),
            'open_fulltext_paragraphs':sum(f for _,_,f in lookup),'species_links':sum(len(a['subjects']) for a in articles),
            'articles':[{'doi':doi,'abstract':bool(a),'open_fulltext':bool(f),'open_paragraphs':f} for doi,a,f in lookup],
            'manifest_sha256':manifest,'checkpoint_modified':False}


def requested_kind(question):
    if re.search(r'toàn văn|full[ -]?text|bản mở',question,re.I):
        return 'open_fulltext'
    if re.search(r'abstract|tóm tắt',question,re.I):
        return 'abstract'
    return None


def explicit_doi(question):
    match=re.search(r'\b10\.\d{4,9}/[^\s<>"?]+',question,re.I)
    return doi_key(match[0].rstrip('.,;')) if match else None


def _query_terms(question):
    stop={'bài','báo','tài','liệu','nghiên','cứu','cho','tôi','xem','về','và','của','có','nào','là','toàn','văn','tóm','tắt'}
    terms=[term for term in dict.fromkeys(re.findall(r'\w{2,}',question.casefold())) if term not in stop and len(term)<=40]
    return ' | '.join(terms[:24])


def search_literature(question,*,entity_id=None,limit=8,preferred_kind=None):
    doi=explicit_doi(question)
    term_query=_query_terms(question)
    if not (doi or entity_id) and not term_query:
        return []
    dsn,schema=settings()
    ident=sql.Identifier(schema)
    with psycopg.connect(dsn,connect_timeout=5,options='-c default_transaction_read_only=on') as conn:
        if not _available(conn,schema):
            return []
        conn.execute("SET LOCAL statement_timeout='12s'")
        results=conn.execute(sql.SQL('''
            WITH term AS (SELECT to_tsquery('simple',%s) AS query)
            SELECT a.doi,a.title,a.publication_year,a.journal,a.metadata,link.entity_id,link.scientific_name,
                   best.kind,best.ordinal,best.heading,best.content,best.source_name,best.source_url,best.license_url,
                   EXISTS (SELECT 1 FROM {s}.assistant_literature_sections b WHERE b.doi=a.doi AND b.kind='abstract'),
                   EXISTS (SELECT 1 FROM {s}.assistant_literature_sections b WHERE b.doi=a.doi AND b.kind='open_fulltext')
            FROM {s}.assistant_literature_articles a CROSS JOIN term
            JOIN LATERAL (
                SELECT b.entity_id,b.scientific_name FROM {s}.assistant_literature_species b
                WHERE b.doi=a.doi AND (%s::text IS NULL OR b.entity_id=%s) ORDER BY b.entity_id LIMIT 1
            ) link ON TRUE
            LEFT JOIN LATERAL (
                SELECT t.* FROM {s}.assistant_literature_sections t WHERE t.doi=a.doi
                ORDER BY CASE WHEN t.kind=%s THEN 0 WHEN t.kind='abstract' THEN 1 ELSE 2 END,
                    ts_rank_cd(to_tsvector('simple',t.content),term.query) DESC,t.ordinal LIMIT 1
            ) best ON TRUE
            WHERE (%s::text IS NULL OR a.doi=%s) AND (%s OR
                   to_tsvector('simple',a.title || ' ' || link.scientific_name) @@ term.query OR
                   EXISTS (SELECT 1 FROM {s}.assistant_literature_sections t
                           WHERE t.doi=a.doi AND to_tsvector('simple',t.content) @@ term.query))
            ORDER BY
                CASE WHEN best.kind=%s THEN 0 ELSE 1 END,
                ts_rank_cd(to_tsvector('simple',a.title || ' ' || link.scientific_name),term.query) DESC,
                a.publication_year DESC NULLS LAST,a.doi
            LIMIT %s
        ''').format(s=ident),(term_query,entity_id,entity_id,preferred_kind,doi,doi,bool(doi or entity_id),preferred_kind,limit)).fetchall()
    docs=[]
    for doi,title,year,journal,metadata,entity,scientific,kind,ordinal,heading,content,source,url,license_url,has_abstract,has_open in results:
        source=source or ('Europe PMC' if 'europepmc' in metadata.get('providers',[]) else 'Crossref')
        canonical_url='https://doi.org/'+doi
        section=kind or 'metadata'
        # The searchable body is retained in PostgreSQL. The evidence reply carries a short cited excerpt.
        words=(content or '').split()
        bound=24 if kind=='abstract' else 72
        excerpt=' '.join(words[:bound])+('…' if len(words)>bound else '')
        rendered=' '.join(filter(None,(f'{title} ({scientific})',excerpt)))
        docs.append({'document_id':f'literature:{doi}:{section}:{ordinal or 0}','doi':doi,
                     'entity_id':entity,'section':section,'title':title,'content':rendered,
                     'source_name':source,'source_url':canonical_url,'group':'literature',
                     'content_hash':hashlib.sha256(rendered.encode()).hexdigest(),
                     'metadata':{'doi':doi,'publication_year':year,'journal':journal,'section_kind':section,
                                 'section_heading':heading,'has_abstract':has_abstract,'has_open_fulltext':has_open,
                                 'section_source_url':url,'license':license_url,'excerpt':excerpt}})
    return docs


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',required=True,type=Path)
    parser.add_argument('--snapshot',required=True,type=Path)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:
        parser.error('--execute required to write the 18 DOI records')
    load_db_env(args.env_file)
    print(json.dumps(import_snapshot(args.snapshot),indent=2,ensure_ascii=False))
