"""Relate Vietnamese GBIF records to the actual footprints of stored GEE measurements."""

from psycopg import sql


# Measure from the original GEE footprint boundary, in metres.
NEARBY_LIMIT_M = 500
MAP_VARIABLES = {'ndvi', 'air_temperature_c', 'soil_temperature_0_7cm_c', 'relative_humidity_pct',
                 'soil_water_0_7cm', 'lst_day_c', 'lst_night_c'}


def nearby_species_regions(conn, schema, species_tables):
    """Bulk version of the point-to-footprint join used by the training labels."""
    query = sql.SQL('''
        WITH points AS MATERIALIZED (
            SELECT r.region_key, o.gbif_occurrence_key, r.aoi_geom,
                   ST_SetSRID(ST_MakePoint(o.longitude,o.latitude),4326) AS geom
            FROM {s}.gee_regions r JOIN {s}.gee_boundaries b USING(boundary_sha256)
            JOIN {s}.gbif_occurrences o ON
                o.longitude BETWEEN ST_XMin(r.aoi_geom)-0.01 AND ST_XMax(r.aoi_geom)+0.01
                AND o.latitude BETWEEN ST_YMin(r.aoi_geom)-0.01 AND ST_YMax(r.aoi_geom)+0.01
            WHERE b.country_code='VN' AND upper(o.source_payload::jsonb->>'countryCode')='VN'
              AND NOT coalesce(o.has_geospatial_issue,false)
              AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
        ), distances AS MATERIALIZED (
            SELECT region_key, gbif_occurrence_key, ST_Distance(aoi_geom::geography,geom::geography) AS metres
            FROM points WHERE ST_DWithin(aoi_geom::geography,geom::geography,%s)
        )
        SELECT m.source_table, m.species_id, d.region_key, min(d.metres) AS distance_m
        FROM distances d JOIN {s}.species_gbif_occurrence_matches m USING(gbif_occurrence_key)
        WHERE m.source_table=ANY(%s)
        GROUP BY 1,2,3 HAVING min(d.metres)>0 ORDER BY 1,2,3
    ''').format(s=sql.Identifier(schema))
    return conn.execute(query, (NEARBY_LIMIT_M, list(species_tables))).fetchall()


def nearby_measurements(table, species_id, variables, first, last, occurrence_key=None, *, month=None):
    """Find the nearest measured footprint for a missing variable, never another point sample."""
    if not variables or (occurrence_key is not None and not 0 < int(occurrence_key) < 2**63):
        return []
    import psycopg
    from .data import settings

    dsn, schema = settings()
    query = sql.SQL('''
        WITH observations AS MATERIALIZED (
            SELECT DISTINCT ST_SetSRID(ST_MakePoint(o.longitude, o.latitude), 4326) AS geom
            FROM {s}.species_gbif_occurrence_matches m JOIN {s}.gbif_occurrences o USING(gbif_occurrence_key)
            WHERE m.source_table=%s AND m.species_id=%s
              AND upper(o.source_payload::jsonb->>'countryCode')='VN'
              AND NOT coalesce(o.has_geospatial_issue,false)
              AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
              AND (%s::bigint IS NULL OR o.gbif_occurrence_key=%s::bigint)
        ), distances AS (
            SELECT r.region_key, min(ST_Distance(r.aoi_geom::geography, p.geom::geography)) AS distance_m
            FROM observations p
            JOIN {s}.gee_regions r ON r.aoi_geom && ST_Expand(p.geom, 0.01)
              AND ST_DWithin(r.aoi_geom::geography, p.geom::geography, %s)
            JOIN {s}.gee_boundaries b USING(boundary_sha256)
            WHERE b.country_code='VN'
            GROUP BY r.region_key
        ), ranked AS (
            SELECT e.*, d.distance_m, row_number() OVER (
              PARTITION BY e.variable ORDER BY d.distance_m, e.period_end DESC, e.period_start DESC,
                e.region_key, e.source_id, e.run_id, e.evidence_id
            ) AS position
            FROM distances d JOIN {s}.gee_environmental_values e USING(region_key)
            WHERE d.distance_m > 0 AND e.variable=ANY(%s) AND e.static_reference IS FALSE
              AND e.value IS NOT NULL AND e.availability='available'
              AND e.spatial_support IS DISTINCT FROM 'native_grid_pixel_at_occurrence'
              AND e.period_start IS NOT NULL AND e.period_end IS NOT NULL
              AND (%s::date IS NULL OR (e.period_start >= %s::date AND e.period_end <= %s::date))
              AND (%s::int IS NULL OR EXTRACT(MONTH FROM e.period_start)=%s::int)
        )
        SELECT region_key, variable, value, unit, period_start, period_end, source_id, catalog_url,
               availability, spatial_support, run_id, evidence_id, distance_m
        FROM ranked WHERE position=1 ORDER BY variable
    ''').format(s=sql.Identifier(schema))
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout = '10s'")
        return conn.execute(query, (table, species_id, occurrence_key, occurrence_key, NEARBY_LIMIT_M,
                                    variables, first, first, last, month, month)).fetchall()


def measurement_coverage(regions, anchors, variables):
    """Report which periods exist in the same scope when the requested period is empty."""
    import psycopg
    from .data import settings

    dsn, schema = settings()
    query = sql.SQL('''
        SELECT e.variable, min(e.period_start), max(e.period_end)
        FROM {s}.gee_environmental_values e JOIN {s}.gee_regions r USING(region_key)
        JOIN {s}.gee_boundaries b USING(boundary_sha256)
        WHERE e.region_key=ANY(%s) AND e.variable=ANY(%s) AND b.country_code='VN'
          AND e.static_reference IS FALSE AND e.value IS NOT NULL
          AND (e.availability='available' OR (e.availability='available_point_sample' AND e.region_key=ANY(%s)))
          AND e.period_start IS NOT NULL AND e.period_end IS NOT NULL
        GROUP BY e.variable ORDER BY e.variable
    ''').format(s=sql.Identifier(schema))
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout = '10s'")
        return conn.execute(query, (regions, variables, anchors)).fetchall()


def environmental_layer(metrics):
    """Return only displayed metrics, using the assistant map's precision for point buffers."""
    records = [metric for metric in metrics if metric['variable'] in MAP_VARIABLES]
    if not records:
        return None
    import psycopg
    from .data import settings

    dsn, schema = settings()
    query = sql.SQL('''
        SELECT r.region_key, ST_AsGeoJSON(CASE WHEN GeometryType(r.input_geom)='POINT' THEN
            ST_MakeEnvelope(round(ST_X(r.input_geom)::numeric, 1)-0.05,
                            round(ST_Y(r.input_geom)::numeric, 1)-0.05,
                            round(ST_X(r.input_geom)::numeric, 1)+0.05,
                            round(ST_Y(r.input_geom)::numeric, 1)+0.05, 4326)
            ELSE r.aoi_geom END, 6)::jsonb, GeometryType(r.input_geom)='POINT'
        FROM {s}.gee_regions r JOIN {s}.gee_boundaries b USING(boundary_sha256)
        WHERE b.country_code='VN' AND r.region_key=ANY(%s)
    ''').format(s=sql.Identifier(schema))
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout = '10s'")
        shapes = {key: (geometry, blurred) for key, geometry, blurred in conn.execute(
            query, (list({record['region_key'] for record in records}),))}
    features = [{'type': 'Feature', 'geometry': shapes[record['region_key']][0],
                 'properties': {**record, 'display_generalized': shapes[record['region_key']][1]}}
                for record in records if record['region_key'] in shapes]
    return {'type': 'FeatureCollection', 'features': features} if features else None


def occurrence_coverage(conn, schema, table, species_id, occurrence_key=None):
    query = sql.SQL('''
        WITH points AS (
            SELECT DISTINCT o.gbif_occurrence_key,
                ST_SetSRID(ST_MakePoint(o.longitude,o.latitude),4326) AS geom
            FROM {schema}.species_gbif_occurrence_matches m
            JOIN {schema}.gbif_occurrences o USING (gbif_occurrence_key)
            WHERE m.source_table=%s AND m.species_id=%s
              AND upper(o.source_payload::jsonb->>'countryCode')='VN'
              AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
              AND NOT coalesce(o.has_geospatial_issue,false)
              AND (%s::bigint IS NULL OR o.gbif_occurrence_key=%s::bigint)
        ), matches AS (
            SELECT p.gbif_occurrence_key,r.region_key,g.gbif_occurrence_key IS NOT NULL AS anchor
            FROM points p
            JOIN {schema}.gee_regions r ON ST_Covers(r.aoi_geom,p.geom)
            JOIN {schema}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256
            LEFT JOIN {schema}.gee_region_occurrences g
                ON g.region_key=r.region_key AND g.gbif_occurrence_key=p.gbif_occurrence_key
                AND g.link_kind='anchor'
            WHERE b.country_code='VN'
        )
        SELECT (SELECT count(*) FROM points),count(DISTINCT gbif_occurrence_key),
               ARRAY(SELECT DISTINCT region_key FROM matches ORDER BY region_key),
               ARRAY(SELECT DISTINCT region_key FROM matches WHERE anchor ORDER BY region_key)
        FROM matches
    ''').format(schema=sql.Identifier(schema))
    # The public selection format permits a longer ID than PostgreSQL bigint.
    if occurrence_key is not None and not 0 < int(occurrence_key) < 2**63:
        return {'coordinate_count': 0, 'covered_count': 0, 'gee_regions': [], 'anchor_regions': []}
    coordinates, covered, regions, anchors = conn.execute(
        query, (table, species_id, occurrence_key, occurrence_key)
    ).fetchone()
    return {'coordinate_count': coordinates, 'covered_count': covered,
            'gee_regions': regions, 'anchor_regions': anchors}
