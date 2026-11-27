"""Project image metadata lookup, never loads image bytes into model prompts."""

from urllib.parse import quote
import psycopg
from psycopg import sql
from biodiversity_ai.assistant.ingestion.postgres import PostgresSettings, SPECIES_SOURCE_TABLES


def project_media(hits):
    settings = PostgresSettings.from_env()
    result, seen = [], set()
    with psycopg.connect(settings.dsn, connect_timeout=5) as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout = '5000ms'")
        for number, hit in enumerate(hits, 1):
            table = hit.document.metadata.get('source_table')
            species = hit.document.metadata.get('species_id')
            if table not in SPECIES_SOURCE_TABLES or not species or (table, species) in seen:
                continue
            seen.add((table, species))
            rows = connection.execute(sql.SQL('SELECT image_order, caption FROM {} WHERE source_table=%s AND species_id=%s ORDER BY image_order LIMIT 3').format(sql.Identifier(settings.schema, 'species_images')), (table, species)).fetchall()
            for order, caption in rows:
                result.append({'type': 'image', 'url': f'/api/species/{quote(table, safe="")}/{quote(species, safe="")}/images/{order}',
                               'source_number': number, 'caption': caption, 'license': None, 'creator': None})
    return result
