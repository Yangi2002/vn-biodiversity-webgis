"""Stream approved biological narrative from PostgreSQL without exporting by default."""
import hashlib
import html
import re
from contextlib import nullcontext
import unicodedata
import psycopg
from psycopg import sql
from .data import settings,safe_source_url
from .retrieval import SPECIES_TABLES,NARRATIVE_FIELDS

# Explicitly scoped scientific fields; account, workflow and API keys are never read.
REFERENCES = {
    'vnredlist_profiles': ('profile_id','vietnamese_name','scientific_name','page_url',
        ('distribution_vietnam','biological_ecology','habitat','threats','conservation_status','protection_measures')),
    'national_parks_vn': ('park_id','title',None,'detail_url',
        ('da_dang_sinh_hoc','he_thuc_vat','he_dong_vat','muc_tieu_nhiem_vu')),
    'nature_reserves': ('source_id','name',None,'detail_url',('description','conservation_criteria')),
    'nature_reserve_ecosystems': ('ecosystem_id','inventory_name',None,None,
        ('vegetation_cover','ecological_status','ecosystem_structure','description','source_citation')),
    'conservation_terms': ('term_id','term_text',None,'canonical_url',('description',)),
}


def clean_narrative(value):
    """Strip markup; reject obvious credentials/contact material before training."""
    if not isinstance(value,str):return ''
    value=re.sub(r'<(script|style)\b[^>]*>.*?</\1>', ' ', value, flags=re.I|re.S)
    value=html.unescape(re.sub(r'</?[A-Za-z][^>]*>', ' ', value))
    from .cleaning import strip_noise
    value=strip_noise(value)
    value=' '.join(value.split())
    if re.search(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|\b(?:password|passwd|api[_ -]?key|access[_ -]?token)\s*[:=]',value,re.I):return ''
    return value


def entity_partition(table, species_id, scientific_name=None):
    """Stable entity-level partition; not an independent external benchmark."""
    identity=' '.join(unicodedata.normalize('NFKC',scientific_name or '').casefold().split())
    key='scientific:'+identity if identity else f'{table}:{species_id}'
    value=int(hashlib.sha256(key.encode()).hexdigest()[:8],16)%100
    return 'train' if value<80 else 'validation' if value<90 else 'test'


def stream_species(batch_size=128, *, connection=None):
    if not 1<=batch_size<=1000:raise ValueError('Invalid batch size')
    dsn,schema=settings()
    context=nullcontext(connection) if connection is not None else psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on')
    with context as conn:
        if connection is None:conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        for table in SPECIES_TABLES:
            url=sql.SQL('NULL::text') if table in {'algae_db_vn','protista_db_vn'} else sql.Identifier('detail_url')
            stmt=sql.SQL('SELECT species_id,ten_viet_nam,ten_latin,{},{} FROM {}.{} ORDER BY species_id').format(url,sql.SQL(',').join(map(sql.Identifier,NARRATIVE_FIELDS)),sql.Identifier(schema),sql.Identifier(table))
            with conn.cursor(name='stac_species_stream') as cursor:
                cursor.execute(stmt)
                while batch:=cursor.fetchmany(batch_size):
                    for pk,common,scientific,url,*values in batch:
                        if pk is None:continue
                        entity=f'{table}:{pk}'
                        for field,value in zip(NARRATIVE_FIELDS,values):
                            text=clean_narrative(value)
                            if not text:continue
                            yield {'entity_id':entity,'partition':entity_partition(table,str(pk),scientific),
                                   'common_name':common,'scientific_name':scientific,'field':field,
                                   'content':text,'content_sha256':hashlib.sha256(text.encode()).hexdigest(),
                                   'source_table':table,'source_url':safe_source_url(url)}


def stream_references(batch_size=128, *, connection=None):
    if not 1<=batch_size<=1000:raise ValueError('Invalid batch size')
    dsn,schema=settings()
    context=nullcontext(connection) if connection is not None else psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on')
    with context as conn:
        if connection is None:conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        for table,(pk_col,name_col,sci_col,url_col,fields) in REFERENCES.items():
            sci=sql.Identifier(sci_col) if sci_col else sql.SQL('NULL::text')
            url=sql.Identifier(url_col) if url_col else sql.SQL('NULL::text')
            stmt=sql.SQL('SELECT {},{},{},{},{} FROM {}.{} ORDER BY {}').format(
                sql.Identifier(pk_col),sql.Identifier(name_col),sci,url,sql.SQL(',').join(map(sql.Identifier,fields)),
                sql.Identifier(schema),sql.Identifier(table),sql.Identifier(pk_col))
            with conn.cursor(name='stac_reference_stream') as cursor:
                cursor.execute(stmt)
                while batch:=cursor.fetchmany(batch_size):
                    for pk,common,scientific,source_url,*values in batch:
                        if pk is None:continue
                        for field,value in zip(fields,values):
                            text=clean_narrative(value)
                            if not text:continue
                            yield {'entity_id':f'{table}:{pk}','partition':entity_partition(table,str(pk),scientific),
                                   'common_name':common,'scientific_name':scientific,'field':field,'content':text,
                                   'content_sha256':hashlib.sha256(text.encode()).hexdigest(),
                                   'source_table':table,'source_url':safe_source_url(source_url)}


def stream_corpus():
    dsn,_=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        yield from stream_species(connection=conn)
        yield from stream_references(connection=conn)
        yield from stream_literature(connection=conn)


def stream_literature(batch_size=128, *, connection=None):
    """Only explicitly open licensed literature; do not assume rights for unknown records."""
    if not 1<=batch_size<=1000:raise ValueError('Invalid batch size')
    dsn,schema=settings()
    context=nullcontext(connection) if connection is not None else psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on')
    with context as conn:
        if connection is None:conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        query=sql.SQL("SELECT document_id,entity_id,title,content,source_name,source_url,metadata::jsonb FROM {}.assistant_corpus_embeddings WHERE source_name IN (%s,%s) ORDER BY document_id").format(sql.Identifier(schema))
        with conn.cursor(name='stac_literature_stream') as cursor:
            cursor.execute(query,('Europe PMC','Crossref'))
            while batch:=cursor.fetchmany(batch_size):
                for doc,entity,title,content,source,url,meta in batch:
                    meta=meta if isinstance(meta,dict) else {}
                    license_name=' '.join(str(meta.get('license') or '').casefold().split())
                    if str(meta.get('open_access')).casefold()!='true' or license_name not in {'cc by','cc by-nc','cc0'}:
                        continue
                    text=clean_narrative(content)
                    if not doc or not text:continue
                    # Literature is considered for the Vietnam project only when
                    # its title or text explicitly mentions Vietnam; this is a
                    # scope filter, not a claim about where a species occurs.
                    scope=(str(title or '')+' '+text).casefold()
                    if 'vietnam' not in scope and 'việt nam' not in scope:continue
                    doi=meta.get('doi')
                    identity=str(doi or entity or doc)
                    yield {'entity_id':'literature:'+identity,'partition':entity_partition('literature',identity),
                           'common_name':title,'scientific_name':None,'field':'article_text','content':text,
                           'content_sha256':hashlib.sha256(text.encode()).hexdigest(),'source_table':'assistant_corpus_embeddings',
                           'source_name':source,'source_url':safe_source_url(url),'document_id':doc,'license':license_name,'doi':doi}
