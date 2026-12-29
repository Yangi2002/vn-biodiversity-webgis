"""Resolve species observations and GEE footprints within a named reserve."""

import psycopg
from psycopg import sql

from .data import safe_source_url, settings


def reserve_observation_links(conn, schema):
    """Sample verified species–reserve observations independently of GEE coverage."""
    statement = sql.SQL('''
        WITH observations AS (
            SELECT m.source_table, m.species_id, a.source_id, a.name, a.detail_url,
                   min(o.gbif_occurrence_key) AS example_key, count(DISTINCT o.gbif_occurrence_key) AS records
            FROM {s}.nature_reserves a
            JOIN {s}.nature_reserve_occurrence_matches n ON a.source_id = n.reserve_source_id
            JOIN {s}.gbif_occurrences o USING (gbif_occurrence_key)
            JOIN {s}.species_gbif_occurrence_matches m USING (gbif_occurrence_key)
            WHERE a.detail_url IS NOT NULL AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
              AND NOT coalesce(o.has_geospatial_issue, false)
              AND upper(o.source_payload::jsonb->>'countryCode') = 'VN'
              AND ST_Covers(a.boundary_geom, ST_SetSRID(ST_MakePoint(o.longitude, o.latitude), 4326))
            GROUP BY 1, 2, 3, 4, 5
        ), ranked AS (
            SELECT *, row_number() OVER (PARTITION BY source_id, source_table
                   ORDER BY records DESC, species_id) AS rank FROM observations
        )
        SELECT source_table, species_id, source_id, name, detail_url, NULL, example_key, records
        FROM ranked WHERE rank <= 8 ORDER BY source_table, species_id, source_id
    ''').format(s=sql.Identifier(schema))
    return conn.execute(statement).fetchall()


def ndvi_reserve_links(conn, schema):
    """Join actual NDVI footprints to the same valid GBIF point inside a reserve."""
    statement = sql.SQL('''
        WITH footprints AS MATERIALIZED (
            SELECT DISTINCT a.source_id, a.name, a.detail_url, a.boundary_geom, r.region_key, r.aoi_geom
            FROM {s}.nature_reserves a
            JOIN {s}.gee_regions r ON ST_Intersects(a.boundary_geom, r.aoi_geom)
            JOIN {s}.gee_boundaries b USING (boundary_sha256)
            WHERE b.country_code = 'VN' AND EXISTS (
                SELECT 1 FROM {s}.gee_environmental_values e WHERE e.region_key = r.region_key
                AND e.variable = 'ndvi' AND e.availability = 'available' AND NOT e.static_reference
                AND e.value BETWEEN -1 AND 1 AND e.period_start IS NOT NULL AND e.period_end IS NOT NULL
            )
        )
        SELECT m.source_table, m.species_id, f.source_id, f.name, f.detail_url, f.region_key,
               min(o.gbif_occurrence_key), count(DISTINCT o.gbif_occurrence_key)
        FROM footprints f
        JOIN {s}.nature_reserve_occurrence_matches n ON n.reserve_source_id = f.source_id
        JOIN {s}.gbif_occurrences o USING (gbif_occurrence_key)
        JOIN {s}.species_gbif_occurrence_matches m USING (gbif_occurrence_key)
        WHERE o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
          AND NOT coalesce(o.has_geospatial_issue, false)
          AND upper(o.source_payload::jsonb->>'countryCode') = 'VN'
          AND ST_Covers(f.boundary_geom, ST_SetSRID(ST_MakePoint(o.longitude, o.latitude), 4326))
          AND ST_Covers(f.aoi_geom, ST_SetSRID(ST_MakePoint(o.longitude, o.latitude), 4326))
        GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 6
    ''').format(s=sql.Identifier(schema))
    return conn.execute(statement).fetchall()


def reserve_scope(area, species):
    table, species_id = species['id'].split(':', 1)
    dsn, schema = settings()
    statement = sql.SQL('''
        WITH points AS MATERIALIZED (
            SELECT DISTINCT o.gbif_occurrence_key,
                ST_SetSRID(ST_MakePoint(o.longitude, o.latitude), 4326) AS geom
            FROM {s}.nature_reserve_occurrence_matches n
            JOIN {s}.species_gbif_occurrence_matches m USING (gbif_occurrence_key)
            JOIN {s}.gbif_occurrences o USING (gbif_occurrence_key)
            JOIN {s}.nature_reserves a ON a.source_id = n.reserve_source_id
            WHERE n.reserve_source_id = %s AND m.source_table = %s AND m.species_id = %s
              AND upper(o.source_payload::jsonb->>'countryCode') = 'VN'
              AND NOT coalesce(o.has_geospatial_issue, false)
              AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
              AND ST_Covers(a.boundary_geom, ST_SetSRID(ST_MakePoint(o.longitude, o.latitude), 4326))
        ), footprints AS (
            SELECT DISTINCT r.region_key, p.gbif_occurrence_key, g.link_kind = 'anchor' AS anchor
            FROM points p
            JOIN {s}.gee_regions r ON ST_Covers(r.aoi_geom, p.geom)
            JOIN {s}.gee_boundaries b ON b.boundary_sha256 = r.boundary_sha256 AND b.country_code = 'VN'
            LEFT JOIN {s}.gee_region_occurrences g USING (region_key, gbif_occurrence_key)
        )
        SELECT (SELECT count(*) FROM points),
            ARRAY(SELECT gbif_occurrence_key FROM points ORDER BY gbif_occurrence_key LIMIT 5),
            coalesce((SELECT jsonb_object_agg(region_key, occurrence_ids) FROM (
                SELECT region_key, (array_agg(DISTINCT gbif_occurrence_key ORDER BY gbif_occurrence_key))[1:5]
                    AS occurrence_ids FROM footprints GROUP BY region_key
            ) AS by_region), '{{}}'::jsonb),
            ARRAY(SELECT DISTINCT region_key FROM footprints WHERE anchor ORDER BY region_key)
    ''').format(s=sql.Identifier(schema))
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout = '15s'")
        count, occurrences, regions, anchors = conn.execute(statement, (area['id'], table, species_id)).fetchone()
    return {'kind': 'reserve', 'label': area['name'], 'reserve_id': area['id'],
            'species_id': species['id'], 'record_count': count, 'occurrence_ids': occurrences,
            'gee_regions': sorted(regions), 'region_occurrences': regions, 'anchor_regions': anchors}


def reserve_documents(area, species, scope):
    name = species.get('scientific_name') or species.get('common_name') or species['id']
    sources = []
    source_url = safe_source_url(species.get('source_url'))
    if species.get('common_name') and species.get('scientific_name') and source_url:
        sources.append({'document_id': species['id'] + ':identity', 'group': 'species',
                        'entity_id': 'species:' + species['id'], 'source_name': species['id'].split(':', 1)[0],
                        'source_field': 'identity', 'source_url': source_url,
                        'content': f"{species['common_name']} có tên khoa học là {species['scientific_name'].rstrip('.')}."})
    if scope['record_count']:
        sources.append({
            'document_id': f"reserve-occurrences:{area['id']}:{species['id']}", 'group': 'occurrence',
            'title': f"Ghi nhận GBIF tại {area['name']}", 'source_name': 'GBIF / WebGIS',
            'source_url': f"https://www.gbif.org/occurrence/{scope['occurrence_ids'][0]}",
            'content': f"Qua các kỳ quan sát đã lưu, kho WebGIS có {scope['record_count']} bản ghi GBIF của {name} có tọa độ trong ranh giới {area['name']}.",
            'provenance': {'reserve_id': area['id'], 'species_id': species['id'],
                           'occurrence_ids': scope['occurrence_ids'], 'record_count': scope['record_count']},
        })
    if safe_source_url(area.get('source_url')):
        sources.append({'document_id': f"nature_reserves:{area['id']}", 'group': 'area',
                        'title': area['name'], 'source_name': 'Hồ sơ khu bảo tồn',
                        'source_url': safe_source_url(area['source_url']),
                        'content': f"Phạm vi đối chiếu là ranh giới {area['name']} theo hồ sơ khu bảo tồn trong WebGIS."})
    return sources


def answer_in_reserve(question, bundle, start=None, end=None):
    from .assistant_context import environmental_context, measurement_evidence, mentions_gee
    from .place_evidence import add_cited_section

    areas = [area for area in bundle['areas'] if area['table'] == 'nature_reserves']
    if len(areas) != 1:
        return {'status': 'insufficient_evidence', 'answer': 'Câu hỏi khớp nhiều hồ sơ khu vực. Anh chọn tên khu bảo tồn cụ thể.',
                'sources': [], 'answer_origin': 'evidence_policy', 'citation_numbers_valid': True,
                'finish_reason': 'ambiguous_reserve'}
    area, = areas
    species = bundle['species']
    scope = reserve_scope(area, species)
    context, metrics = environmental_context(question, bundle, start, end, place_scope=scope)
    reply = {'status': 'generated', 'answer': '', 'sources': [], 'answer_origin': 'database_query',
             'citation_numbers_valid': True, 'model_inference_executed': False,
             'finish_reason': 'reserve_occurrences', 'reserve_context': scope,
             'environmental_context': context, 'environmental_metrics': metrics}
    add_cited_section(reply, reserve_documents(area, species, scope), heading='')
    if not scope['record_count']:
        reply['answer'] += f"\n\nKho hiện chưa có bản ghi GBIF hợp lệ của loài trong ranh giới {area['name']}."
    if context:
        show_engine = mentions_gee(question)
        measurements = measurement_evidence(metrics, 'reserve', show_engine=show_engine)
        for document in measurements:
            document['provenance'] = {'reserve_id': scope['reserve_id'], 'species_id': scope['species_id'],
                                      'region_occurrences': {record['region_key']: scope['region_occurrences'][record['region_key']]
                                                             for record in document['measurement_records']}}
        add_cited_section(reply, measurements, heading='Số liệu tại vùng đo' + (' GEE' if show_engine else ''))
        reply['answer'] += '\n\n' + context['message']
    reply['answer'] = reply['answer'].strip()
    return reply
