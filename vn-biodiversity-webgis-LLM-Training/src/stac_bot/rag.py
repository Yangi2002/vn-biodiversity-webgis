"""Read-only retrieval from PostgreSQL; returns evidence, never fabricated answers."""
from collections import defaultdict
import hashlib
import math
import psycopg
from psycopg import sql
from .data import settings,safe_source_url

LITERATURE_SOURCES=('Europe PMC','Crossref','PubMed Central')
CORPUS_SOURCES=('animal_db_vn','plant_db_vn','insect_db_vn','fungi_db_vn','algae_db_vn','protista_db_vn')+LITERATURE_SOURCES


def reciprocal_rank(orders, *, k=60, limit=10):
    if k < 1 or limit < 1: raise ValueError('Invalid rank configuration')
    scores=defaultdict(float); documents={}
    for order in orders:
        seen=set()
        for rank,doc in enumerate(order,1):
            identity=doc['document_id']
            if identity in seen:continue
            seen.add(identity);documents.setdefault(identity,doc)
            scores[identity]+=1/(k+rank)
    return [{**documents[key],'retrieval_score':scores[key]} for key in sorted(scores,key=lambda key:(-scores[key],key))[:limit]]


def search(question, *, vector=None, embedding_model=None, reranker=None, reranker_model=None, limit=10,
           entity_id=None, source_names=CORPUS_SOURCES, literature_kind=None):
    """Keyword plus optional pgvector search; vectors must match the indexed model."""
    if not isinstance(question,str) or not question.strip() or len(question)>1000 or not 1<=limit<=50:
        raise ValueError('Invalid retrieval query')
    if vector is not None and (not embedding_model or not vector or len(vector)>8192 or any(not math.isfinite(float(x)) for x in vector)):
        raise ValueError('Finite vector and matching embedding model are required')
    if entity_id is not None and (not isinstance(entity_id,str) or not entity_id or len(entity_id)>250):raise ValueError('Invalid entity')
    if not source_names or not set(source_names)<=set(CORPUS_SOURCES):
        raise ValueError('Invalid corpus sources')
    source_names=list(source_names)
    dsn,schema=settings(); results=[]
    fields=sql.SQL('document_id,entity_id,section,title,content,source_name,source_url,content_hash,metadata')
    def transform(rows):
        from .corpus import clean_narrative
        names=('document_id','entity_id','section','title','content','source_name','source_url','content_hash','metadata')
        result=[]
        for row in rows:
            doc=dict(zip(names,row))
            content=clean_narrative(doc['content'])
            if not content:continue
            doc['content']=content
            doc['source_url']=safe_source_url(doc['source_url'])
            doc['display_content_sha256']=hashlib.sha256(content.encode('utf-8')).hexdigest()
            meta=doc.get('metadata') if isinstance(doc.get('metadata'),dict) else {}
            doc['metadata']={k:meta[k] for k in ('doi','journal','license','open_access','publication_year') if k in meta}
            result.append(doc)
        return result
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        query=sql.SQL("SELECT {} FROM {}.assistant_corpus_embeddings WHERE source_name = ANY(%s) AND (%s::text IS NULL OR entity_id=%s) AND to_tsvector('simple',coalesce(title,'') || ' ' || coalesce(content,'')) @@ plainto_tsquery('simple',%s) ORDER BY ts_rank_cd(to_tsvector('simple',coalesce(title,'') || ' ' || coalesce(content,'')),plainto_tsquery('simple',%s)) DESC,document_id LIMIT %s").format(fields,sql.Identifier(schema))
        results.append(transform(conn.execute(query,(source_names,entity_id,entity_id,question,question,limit*3)).fetchall()))
        if vector is not None:
            vector_text='['+','.join(str(float(v)) for v in vector)+']'
            query=sql.SQL('SELECT {} FROM {}.assistant_corpus_embeddings WHERE source_name = ANY(%s) AND (%s::text IS NULL OR entity_id=%s) AND embedding_model=%s AND embedding IS NOT NULL ORDER BY embedding <=> %s::vector,document_id LIMIT %s').format(fields,sql.Identifier(schema))
            results.append(transform(conn.execute(query,(source_names,entity_id,entity_id,embedding_model,vector_text,limit*3)).fetchall()))
    if set(source_names)&set(LITERATURE_SOURCES):
        from .literature import explicit_doi, search_literature
        from .sources import wants_literature
        if set(source_names)<=set(LITERATURE_SOURCES) or wants_literature(question) or explicit_doi(question):
            publication_rows=search_literature(question,entity_id=entity_id,limit=limit,preferred_kind=literature_kind)
            results.insert(0,[doc for doc in publication_rows if doc['source_name'] in source_names])
    fused=reciprocal_rank(results,limit=limit*3 if reranker else limit)
    if reranker:
        scores=reranker.predict([(question,r['content'] or '') for r in fused]) if fused else []
        if len(scores)!=len(fused) or any(not math.isfinite(float(x)) for x in scores):raise ValueError('Invalid reranker output')
        for item,score in zip(fused,scores):item['reranker_score']=float(score)
        fused=sorted(fused,key=lambda item:(-item['reranker_score'],item['document_id']))[:limit]
    return {'evidence':fused,'strategy':('keyword+vector' if vector is not None else 'keyword')+('+reranker' if reranker else ''),'database_read_only':True,'embedding_model':embedding_model,'reranker_model':reranker_model}


class LocalModels:
    """Optional explicitly selected embedding/reranking models, local files only."""
    def __init__(self,embedding_path,index_model,reranker_path=None):
        if not embedding_path or not index_model:raise ValueError('Embedding path and database model ID are required')
        from sentence_transformers import SentenceTransformer,CrossEncoder
        self.embedding=SentenceTransformer(embedding_path,local_files_only=True)
        self.index_model=index_model
        self.reranker_path=reranker_path
        self.reranker=CrossEncoder(reranker_path,local_files_only=True) if reranker_path else None

    def search(self,question,limit=10,entity_id=None):
        vector=self.embedding.encode(question).tolist()
        return search(question,vector=vector,embedding_model=self.index_model,reranker=self.reranker,reranker_model=self.reranker_path,limit=limit,entity_id=entity_id)


def environment(region_key,start,end,limit=200):
    if not isinstance(region_key,str) or not region_key or len(region_key)>200 or not 1<=limit<=1000:
        raise ValueError('Invalid region or limit')
    from datetime import date
    if (start is None)!=(end is None):raise ValueError('Provide both dates or neither for static references only')
    first,last=(date.fromisoformat(start),date.fromisoformat(end)) if start is not None else (None,None)
    if first is not None and first>=last:raise ValueError('End must follow start')
    dsn,schema=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        query=sql.SQL("SELECT e.run_id,e.evidence_id,e.source_id,e.variable,e.unit,e.period_start,e.period_end,e.value,e.availability,e.missing_reason,e.spatial_support,e.catalog_url,e.static_reference,e.reference_start,e.reference_end,e.scale_m,e.original_valid_pixel_fraction FROM {}.gee_environmental_values e JOIN {}.gee_regions r ON r.region_key=e.region_key JOIN {}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256 WHERE e.region_key=%s AND b.country_code='VN' AND ((e.period_start < %s AND e.period_end > %s) OR e.static_reference IS TRUE) ORDER BY e.variable,e.period_start LIMIT %s").format(sql.Identifier(schema),sql.Identifier(schema),sql.Identifier(schema))
        names=('run_id','evidence_id','source_id','variable','unit','period_start','period_end','value','availability','missing_reason','spatial_support','catalog_url','static_reference','reference_start','reference_end','scale_m','original_valid_pixel_fraction')
        # NULL date comparisons cannot admit time-varying records; static references remain explicit.
        rows=conn.execute(query,(region_key,last,first,limit+1)).fetchall()
    records=[dict(zip(names,row)) for row in rows[:limit]]
    from .cleaning import physical_issue
    for record in records:
        record['catalog_url']=safe_source_url(record['catalog_url'])
        issue=physical_issue(record['variable'],record['value'],record['unit'])
        if issue:
            record.update(original_value=record['value'],value=None,availability='invalid_source',missing_reason=issue,quality_issue=issue)
    return {'region_key':region_key,'records':records,'truncated':len(rows)>limit,'database_read_only':True}
