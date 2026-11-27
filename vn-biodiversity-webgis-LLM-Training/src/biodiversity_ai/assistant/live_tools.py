"""Bounded read-only tools for serving, separate from research evaluation."""

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from biodiversity_ai.assistant.contracts import CorpusDocument, RetrievalHit
from biodiversity_ai.assistant.entity_matching import mentions
from biodiversity_ai.assistant.ingestion.postgres import PostgresSettings, SPECIES_SOURCE_TABLES
from biodiversity_ai.assistant.ingestion.scientific_apis import GbifSpeciesClient
from biodiversity_ai.assistant.ingestion.literature_apis import CrossrefLiteratureClient, EuropePmcLiteratureClient


def evidence(provider, title, content, url=None, metadata=None):
    digest = hashlib.sha256((provider + content).encode()).hexdigest()
    return RetrievalHit(document=CorpusDocument(
        document_id=f'live-{digest[:20]}', entity_id=f'live:{provider}', entity_type='source',
        section='live_evidence', title=title, content=content, source_name=provider,
        source_url=url, content_hash=digest, metadata=metadata or {},
    ), score=1.0, rank=1)


def internal_count(question):
    """Only explicit in-system counts; never turn an occurrence count into a species count."""
    q = question.casefold()
    if not any(word in q for word in ('bao nhiêu', 'số lượng loài', 'tổng số loài')):
        return None
    if any(word in q for word in ('gbif', 'inaturalist', 'toàn thế giới')):
        return evidence('Query policy', 'Cần xác định phạm vi thống kê',
                        'Hiện chưa hỗ trợ thống kê đầy đủ từ nguồn ngoài này. Bạn muốn xem số liệu trong hệ thống trước không?')
    groups = {'động vật': 'animal_db_vn', 'thực vật': 'plant_db_vn', 'côn trùng': 'insect_db_vn',
              'nấm': 'fungi_db_vn', 'tảo': 'algae_db_vn'}
    tables = [table for term, table in groups.items() if term in q]
    butterfly = 'bướm' in q
    birds = mentions(q, 'chim') or mentions(q, 'aves')
    if birds:
        tables = ['animal_db_vn']
    if butterfly:
        tables = ['insect_db_vn']
    if not tables and not any(term in q for term in ('tất cả', 'tổng số loài')):
        return evidence('Query policy', 'Nhóm thống kê chưa được hỗ trợ',
                        'Chưa xác định được nhóm phân loại cần đếm. Không được tự dùng tổng số mọi loài để trả lời nhóm này.')
    tables = tables or list(SPECIES_SOURCE_TABLES)
    import psycopg
    from psycopg import sql
    settings = PostgresSettings.from_env()
    queries = [sql.SQL(
        "SELECT to_jsonb(s) || jsonb_build_object('gbif_class', t.class_name) AS data "
        "FROM {} s LEFT JOIN {} t ON t.source_table = {} AND t.species_id = s.species_id"
    ).format(sql.Identifier(settings.schema, table),
             sql.Identifier(settings.schema, 'gbif_taxonomy_cache'), sql.Literal(table)) for table in tables]
    # JSON extraction tolerates the different source schemas without accepting user SQL.
    statement = sql.SQL('WITH records AS ({}) SELECT COUNT(DISTINCT lower(trim(data->>\'ten_latin\'))) FROM records WHERE nullif(trim(data->>\'ten_latin\'), \'\') IS NOT NULL').format(sql.SQL(' UNION ALL ').join(queries))
    params = ()
    if butterfly:
        statement += sql.SQL(" AND (lower(data->>'ten_viet_nam') LIKE %s OR lower(data->>'list_ten_viet_nam') LIKE %s)")
        params = ('%bướm%', '%bướm%')
    elif birds:
        statement += sql.SQL(" AND concat_ws(' ', data->>'lop_nhom', data->>'gbif_class') ~* %s")
        params = (r'\m(chim|aves)\M',)
    with psycopg.connect(settings.dsn, connect_timeout=5) as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout = '10000ms'")
        count = connection.execute(statement, params).fetchone()[0]
    scope = ('Tên Việt Nam chứa bướm; không phải kiểm kê đầy đủ bộ Lepidoptera' if butterfly
             else 'Lớp Chim / Aves trong hồ sơ loài' if birds else ', '.join(tables))
    return evidence('PostgreSQL', 'Thống kê trực tiếp trong hệ thống',
                    f'Trong dữ liệu hệ thống có {count} tên khoa học khác nhau thuộc nhóm được hỏi. '
                    f'Phạm vi: {scope}. Chưa hợp nhất đồng danh. Không phải số occurrence hoặc tổng ngoài tự nhiên. '
                    f'Thời điểm: {datetime.now(timezone.utc).isoformat()}.',
                    metadata={'statistics': {'count': count, 'scope': scope,
                        'unit': 'distinct_scientific_names', 'synonyms_merged': False},
                        'chart': {'type': 'bar', 'labels': [scope], 'values': [count],
                                  'source': 'PostgreSQL', 'scope': 'project_database'}})


class ExternalSources:
    def __init__(self):
        self.cache = {}

    def search(self, question, hits):
        if os.getenv('STAC_EXTERNAL_ENABLED', 'false').lower() != 'true':
            return [], []
        # Resolve a species only when its explicit name occurs in the user's query.
        names = {h.document.metadata.get('scientific_name') for h in hits
                 if any(mentions(question, name)
                        for name in (h.document.metadata.get('scientific_name'), h.document.metadata.get('vietnamese_name')))}
        names.discard(None)
        if len(names) != 1:
            return [], [{'provider': 'resolver', 'status': 'no_unambiguous_species'}]
        name = names.pop()
        if name in self.cache and time.monotonic() - self.cache[name][0] < 900:
            return self.cache[name][1:]
        results, statuses = [], []
        providers = set(os.getenv('STAC_EXTERNAL_PROVIDERS', 'gbif,inaturalist,crossref,europepmc').split(','))
        for provider in sorted(providers, key=lambda p: (p not in {'gbif', 'inaturalist'}, p)):
            try:
                if provider == 'gbif':
                    with GbifSpeciesClient(base_url=os.getenv('GBIF_API_URL', 'https://api.gbif.org/v1'), timeout_seconds=5, max_retries=0) as client:
                        item = client.match(name)
                    if item.canonical_name and item.canonical_name.casefold() == name.casefold():
                        results.append(evidence('GBIF', name, json.dumps(item.taxonomy, ensure_ascii=False), item.source_url))
                elif provider == 'inaturalist':
                    base = os.getenv('INATURALIST_API_URL', 'https://api.inaturalist.org/v1').rstrip('/')
                    with httpx.Client(timeout=5, follow_redirects=False) as client:
                        response = client.get(base + '/taxa', params={'q': name, 'rank': 'species', 'per_page': 3})
                        response.raise_for_status()
                        for taxon in response.json().get('results', []):
                            if str(taxon.get('name', '')).casefold() != name.casefold():
                                continue
                            photo = taxon.get('default_photo') or {}
                            media = []
                            if photo.get('medium_url') and photo.get('license_code'):
                                media.append({'url': photo['medium_url'], 'type': 'image', 'license': photo['license_code'], 'creator': photo.get('attribution')})
                            results.append(evidence('iNaturalist', name,
                                f"Taxon: {name}; rank: {taxon.get('rank')}; observations_count: {taxon.get('observations_count')}. Số quan sát không phải số loài hay số ở Việt Nam.",
                                f"https://www.inaturalist.org/taxa/{int(taxon['id'])}", {'media': media}))
                elif provider in {'crossref', 'europepmc'}:
                    cls = CrossrefLiteratureClient if provider == 'crossref' else EuropePmcLiteratureClient
                    default = 'https://api.crossref.org' if provider == 'crossref' else 'https://www.ebi.ac.uk/europepmc/webservices/rest'
                    with cls(base_url=os.getenv(provider.upper() + '_API_URL', default), timeout_seconds=5, max_retries=0) as client:
                        papers = client.search('"' + name + '"', limit=2)
                    for paper in papers:
                        if name.casefold() not in (paper.title + ' ' + (paper.abstract or '')).casefold():
                            continue
                        results.append(evidence(paper.provider, paper.title,
                            f'Publication metadata: {paper.title}; DOI: {paper.doi}; year: {paper.publication_year}. Metadata only; no full-text findings verified.', paper.source_url))
                else:
                    statuses.append({'provider': provider, 'status': 'unsupported'})
                    continue
                statuses.append({'provider': provider, 'status': 'completed'})
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                statuses.append({'provider': provider, 'status': 'unavailable'})
        if len(self.cache) >= 128:
            self.cache.pop(next(iter(self.cache)))
        if all(s['status'] == 'completed' for s in statuses):
            self.cache[name] = (time.monotonic(), results, statuses)
        return results, statuses
