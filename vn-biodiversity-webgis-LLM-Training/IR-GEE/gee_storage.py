"""PostGIS grid, checked import, and coordinate-based lookup."""

import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

IMPORTER = Path(__file__).resolve().parents[2] / "vn-biodiversity-webgis-DB" / "scripts" / "gee"
sys.path.insert(0, str(IMPORTER))
from import_gee import import_bundle, local_dsn

RECIPE = "ir-gee-vietnam-v1"


def read_connection(env_file):
    return psycopg.connect(
        local_dsn(env_file), connect_timeout=7, options="-c default_transaction_read_only=on",
        row_factory=dict_row,
    )


def grid_snapshot(env_file, cell_metres):
    with read_connection(env_file) as db:
        db.execute("SET LOCAL statement_timeout = '90s'")
        boundary = db.execute("""
            SELECT trim(boundary_sha256) AS geometry_sha256, source, geometry_json AS geometry
            FROM public.gee_boundaries WHERE country_code='VN'
            ORDER BY ST_Area(ST_Transform(boundary_geom,6933)) DESC, boundary_sha256 LIMIT 1
        """).fetchone()
        if boundary is None:
            raise ValueError("PostgreSQL chưa có ranh Việt Nam trong gee_boundaries")

        # Millimetre-scale inset keeps serialized coastline intersections inside the stored boundary.
        rows = db.execute("""
            WITH b AS MATERIALIZED (
                SELECT boundary_geom AS country, ST_Buffer(boundary_geom,-0.00000001) AS inset
                FROM public.gee_boundaries WHERE boundary_sha256=%s AND country_code='VN'
            ), grid AS MATERIALIZED (
                SELECT g.i, g.j, ST_Transform(g.geom,4326) AS geom, b.inset
                FROM b CROSS JOIN LATERAL ST_SquareGrid(%s,ST_Transform(b.country,6933)) g
            ), clipped AS MATERIALIZED (
                SELECT i,j,geom,ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Intersection(geom,inset)),3)) AS aoi
                FROM grid WHERE ST_Intersects(geom,inset)
            ), encoded AS MATERIALIZED (
                SELECT i,j,ST_AsGeoJSON(geom,14,0) AS input,ST_AsGeoJSON(aoi,14,0) AS shape
                FROM clipped WHERE NOT ST_IsEmpty(aoi)
            ), cells AS MATERIALIZED (
                SELECT i,j,input,shape,ST_SetSRID(ST_GeomFromGeoJSON(shape),4326) AS aoi FROM encoded
            ), coverage AS MATERIALIZED (
                SELECT ST_Union(aoi) AS union_geom, bool_and(ST_CoveredBy(aoi, b.country)) AS all_inside
                FROM cells CROSS JOIN b
            ), summary AS MATERIALIZED (
                SELECT ST_Area(ST_Transform(b.country,6933)) AS country_m2,
                    ST_Area(ST_Transform(ST_Difference(b.country,coverage.union_geom),6933)) AS uncovered_m2,
                    coverage.all_inside
                FROM coverage CROSS JOIN b
            )
            SELECT c.i,c.j,c.input::jsonb AS geometry,c.shape::jsonb AS aoi_geometry,
                ST_Area(ST_Transform(c.aoi,6933)) AS area_m2, summary.*
            FROM cells c CROSS JOIN summary
            ORDER BY c.i / 6,c.j / 6,c.i,c.j
        """, (boundary["geometry_sha256"], cell_metres)).fetchall()

    if not rows or not rows[0]["all_inside"]:
        raise ValueError("Không xác minh được tất cả ô nằm trong ranh Việt Nam")
    ratio = 1 - rows[0]["uncovered_m2"] / rows[0]["country_m2"]
    if ratio < 0.99999:
        raise ValueError(f"Lưới chỉ phủ {ratio:.6%} ranh Việt Nam")
    cells = [
        {"region_id": f"vn-grid-{cell_metres}-{row['i']}-{row['j']}",
         "geometry": row["geometry"], "aoi_geometry": row["aoi_geometry"],
         "buffer_m": None, "area_m2": row["area_m2"]}
        for row in rows
    ]
    return boundary, cells, ratio


def import_run(env_file, plan, manifest, rows):
    def check_boundary(db, plan):
        geometry = db.execute("""SELECT geometry_json FROM public.gee_boundaries
            WHERE boundary_sha256=%s AND country_code='VN'""",
            (plan["vietnam_boundary"]["geometry_sha256"],)).fetchone()
        if not geometry or geometry[0] != plan["vietnam_boundary"]["geometry"]:
            raise ValueError("Ranh Việt Nam trong PostgreSQL đã thay đổi sau khi tạo lưới")

    bundle = {
        "plan": plan, "manifest": manifest, "rows": rows, "run_id": manifest["run_id"],
        "features": {row["region_id"]: {"properties": {"region_id": row["region_id"],
                      "grid_cell_m": plan["cell_m"], "recipe": RECIPE}} for row in plan["regions"]},
        "anchors": {}, "job_ids": {row["evidence_id"]: row["job_id"] for row in rows},
    }
    return import_bundle(bundle, local_dsn(env_file), validate_live=check_boundary)


def lookup(env_file, coordinate, species, month):
    with read_connection(env_file) as db:
        db.execute("SET LOCAL statement_timeout = '30s'")
        latest = db.execute("""
            SELECT trim(run_id) AS run_id, analysis_start, analysis_end
            FROM public.gee_runs
            WHERE plan->>'recipe'=%s
              AND (%s::date IS NULL OR (%s::date >= analysis_start AND %s::date < analysis_end))
            ORDER BY analysis_end DESC, imported_at DESC LIMIT 1
        """, (RECIPE, month, month, month)).fetchone()
        if not latest:
            raise ValueError("PostgreSQL chưa có lượt IR-GEE phù hợp")

        if species:
            table, species_id = species.split(":", 1)
            points = db.execute("""
                SELECT o.longitude,o.latitude,array_agg(DISTINCT o.gbif_occurrence_key) AS gbif_keys
                FROM public.species_gbif_occurrence_matches m
                JOIN public.gbif_occurrences o USING(gbif_occurrence_key)
                WHERE m.source_table=%s AND m.species_id=%s
                  AND upper(o.source_payload::jsonb->>'countryCode')='VN'
                  AND NOT coalesce(o.has_geospatial_issue,false)
                  AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
                GROUP BY 1,2 ORDER BY 1,2
            """, (table, species_id)).fetchall()
        else:
            points = [{"latitude": coordinate[0], "longitude": coordinate[1]}]

        for point in points:
            point["cells"] = db.execute("""
                SELECT trim(r.region_key) AS region_key,r.source_region_id
                FROM public.gee_regions r JOIN public.gee_run_regions rr USING(region_key)
                WHERE rr.run_id=%s AND ST_Covers(r.aoi_geom,
                  ST_SetSRID(ST_MakePoint(%s,%s),4326))
                ORDER BY r.source_region_id
            """, (latest["run_id"], point["longitude"], point["latitude"])).fetchall()
            point["measurements"] = db.execute("""
                SELECT DISTINCT ON (r.source_region_id,e.variable,e.source_id)
                    r.source_region_id AS cell, e.variable, e.value, e.unit, e.period_start,
                    e.period_end, e.reference_start, e.reference_end, e.availability,
                    e.missing_reason, e.scale_m, e.source_id, e.catalog_url, e.evidence_id
                FROM public.gee_environmental_values e JOIN public.gee_regions r USING(region_key)
                WHERE e.run_id=%s AND e.region_key=ANY(%s)
                  AND (%s::date IS NULL OR e.period_start=%s::date OR e.static_reference)
                ORDER BY r.source_region_id,e.variable,e.source_id,
                    CASE WHEN e.value IS NULL THEN 1 ELSE 0 END,e.period_end DESC NULLS LAST
            """, (latest["run_id"], [cell["region_key"] for cell in point["cells"]], month, month)).fetchall()
        return {"run": latest, "species": species, "points": points}
