"""Audit what STAC_BOT can read without calling providers or exporting project data."""
import argparse
import json
from pathlib import Path

import psycopg
from psycopg import sql

from .data import load_db_env, settings
from .literature import _available
from .place_evidence import province_catalog, provinces_path
from .rag import CORPUS_SOURCES, LITERATURE_SOURCES
from .retrieval import SPECIES_TABLES
from .sources import SOURCES, configured_providers


def coverage():
    dsn,schema=settings()
    ident=sql.Identifier(schema)
    datasets=(*SPECIES_TABLES,'gbif_occurrences','species_gbif_occurrence_matches',
              'national_parks_vn','nature_reserves','vnredlist_profiles',
              'nature_reserve_documents','nature_reserve_ecosystems','nature_reserve_species_inventories')
    with psycopg.connect(dsn,connect_timeout=5,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        tables={}
        for table in datasets:
            query=sql.SQL('SELECT count(*) FROM {}.{}').format(ident,sql.Identifier(table))
            tables[table]=conn.execute(query).fetchone()[0]
        aggregates=conn.execute(sql.SQL('''
            SELECT source_name,count(*),count(DISTINCT nullif(metadata::jsonb->>'doi','')),count(embedding)
            FROM {}.assistant_corpus_embeddings GROUP BY source_name ORDER BY source_name
        ''').format(ident)).fetchall()
        environment=conn.execute(sql.SQL('''
            SELECT source_id,availability,count(*),count(DISTINCT region_key),min(period_start),max(period_end)
            FROM {}.gee_environmental_values GROUP BY source_id,availability ORDER BY 1,2
        ''').format(ident)).fetchall()
        links=conn.execute(sql.SQL('''
            SELECT m.source_table,count(DISTINCT m.species_id) FROM {}.species_gbif_occurrence_matches m
            JOIN {}.gee_region_occurrences r USING(gbif_occurrence_key) GROUP BY m.source_table ORDER BY 1
        ''').format(ident,ident)).fetchall()
        article_rows=None
        if _available(conn,schema):
            article_rows=conn.execute(sql.SQL('''
                SELECT count(DISTINCT a.doi),count(DISTINCT b.doi) FILTER (WHERE b.kind='abstract'),
                       count(DISTINCT b.doi) FILTER (WHERE b.kind='open_fulltext')
                FROM {s}.assistant_literature_articles a LEFT JOIN {s}.assistant_literature_sections b USING(doi)
            ''').format(s=ident)).fetchone()
    configured=set(configured_providers())
    return {
        'postgresql_read_only': True,
        'scientific_tables':tables,
        'indexed_sections':[{'source':name,'rows':count,'unique_doi':doi,'vector_rows':vectors,
                             'admitted_to_assistant':name in CORPUS_SOURCES,
                             'kind':'literature_or_bibliographic_metadata' if name in LITERATURE_SOURCES else 'local_corpus'}
                            for name,count,doi,vectors in aggregates],
        'gee':[{'source':source,'status':status,'rows':count,'regions':count_regions,
                'month_min':start,'month_max_exclusive':end}
               for source,status,count,count_regions,start,end in environment],
        'species_with_gee_links':dict(links),
        'doi_literature':dict(zip(('metadata','abstract','open_fulltext'),article_rows)) if article_rows else {},
        'provinces_in_webgis_snapshot':len(province_catalog(provinces_path())),
        'api_providers':{name:'configured_on_demand' if name in configured else 'not_configured_for_assistant'
                         for name in SOURCES},
        'live_providers_checked':False,
        'assistance_scope':{'occurrence_rank':'number of stored records, not ecological abundance',
                            'ward_reference':'GADM identifiers attached to GBIF records',
                            'literature':'indexed text and bibliographic metadata; full text is not implied',
                            'vncreatures':'source URLs and records already stored locally'},
    }


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',required=True,type=Path)
    args=parser.parse_args()
    load_db_env(args.env_file)
    print(json.dumps(coverage(),ensure_ascii=False,indent=2,default=str))
