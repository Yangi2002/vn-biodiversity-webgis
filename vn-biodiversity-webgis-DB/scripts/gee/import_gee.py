"""Validate GEE offline; --execute imports into local PostgreSQL in one transaction.

Run with the LLM-Training .venv Python. --apply-schema creates only gee_* tables.
No GEE calls, model calls, occurrence edits, automatic training or embedding.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(WORKSPACE / "vn-biodiversity-webgis-LLM-Training/src"))

STATUSES = {"ok", "no_valid_pixels", "no_images", "incomplete_month",
            "unexpected_monthly_count", "partial_source_period", "open_period"}


class BundleValidationError(ValueError):
    """Credential-free validation messages safe to display at the CLI boundary."""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def require(condition, message):
    if not condition:
        raise BundleValidationError(message)


def region_key(region, boundary_hash):
    return digest({"region": region, "boundary_sha256": boundary_hash})


def load_bundle(run, regions_path):
    """Validate every checkpoint and merged row before any DB connection."""
    from biodiversity_ai.geoai.gee.plan import digest, validate_plan
    from biodiversity_ai.geoai.gee.regions import VietnamPointFilter

    plan, manifest = read_json(run / "plan.json"), read_json(run / "manifest.json")
    validate_plan(plan)
    require(manifest.get("status") == "completed", "Only completed runs may be imported")
    require(not (run / ".collect.lock").exists(), "Collection lock exists")
    require(manifest["plan_sha256"] == plan["plan_sha256"], "Manifest plan mismatch")
    boundary_hash = plan["vietnam_boundary"]["geometry_sha256"]
    require(manifest.get("country_code") == "VN"
            and manifest.get("vietnam_boundary_sha256") == boundary_hash,
            "Manifest Vietnam boundary mismatch")
    require(manifest["sources"] == plan["sources"], "Manifest sources mismatch")
    require(sha(regions_path) == plan["regions_sha256"], "Original regions file hash mismatch")
    geojson = read_json(regions_path)
    require(geojson.get("type") == "FeatureCollection", "Expected original region features")
    features = {str(f["properties"]["region_id"]): f for f in geojson["features"]}
    regions = {r["region_id"]: r for r in plan["regions"]}
    require(len(features) == len(geojson["features"]) == len(regions)
            and set(features) == set(regions), "Original region IDs mismatch")
    country = VietnamPointFilter(plan["vietnam_boundary"])
    anchors = {}
    for rid, region in regions.items():
        require(features[rid]["geometry"] == region["geometry"], "Region geometry mismatch")
        if region["geometry"]["type"] == "Point":
            require(country.contains(*region["geometry"]["coordinates"]),
                    "Occurrence point outside Vietnam boundary")
        key = features[rid]["properties"].get("gbif_occurrence_key")
        if key is not None:
            require(region["geometry"]["type"] == "Point", "GBIF anchors must be points")
            require(str(key).isdigit() and 0 < int(key) < 2**63, "Invalid GBIF anchor key")
            require(rid == "gbif-" + str(key), "GBIF anchor ID mismatch")
            anchors[rid] = int(key)
    outputs = manifest.get("output_sha256", {})
    require(set(outputs) == {"environmental-evidence.jsonl", "environmental-features.csv"},
            "Missing output checksums")
    for name, expected in outputs.items():
        require(sha(run / name) == expected, "Output checksum mismatch: " + name)
    rows = [json.loads(line) for line in (run / "environmental-evidence.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()]
    saved_rows, job_ids = [], {}
    for job in plan["jobs"]:
        saved = read_json(run / (job["job_id"] + ".json"))
        require(saved["job"] == job and saved["plan_sha256"] == plan["plan_sha256"]
                and digest(saved["records"]) == saved["records_sha256"],
                "Checkpoint integrity mismatch: " + job["job_id"])
        require(Counter(r["region_id"] for r in saved["records"])
                == Counter({rid: 1 for rid in regions}), "Checkpoint region coverage mismatch")
        for row in saved["records"]:
            rid, source = row["region_id"], job["source"]
            spec = plan["sources"][source]
            expected_id = digest({"plan": plan["plan_sha256"], "job": job["job_id"],
                                  "region": rid})
            require(row["evidence_id"] == expected_id, "Evidence ID mismatch")
            require(row["source"] == source and row["asset_id"] == spec["asset_id"]
                    and row["start"] == job["start"]
                    and row["end_exclusive"] == job["end_exclusive"], "Record job mismatch")
            require(row["country_code"] == "VN"
                    and row["vietnam_boundary_sha256"] == boundary_hash,
                    "Record Vietnam boundary mismatch")
            require(row["status"] in STATUSES and row["scale_m"] == spec["scale_m"]
                    and row["units"] == spec["units"] and row["method"] == spec["method"]
                    and row["static_reference"] == spec["static"]
                    and row["catalog_url"] == spec["catalog_url"]
                    and row["reference_start"] == (
                        spec["available_start"] if spec["static"] else None)
                    and row["reference_end_exclusive"] == (
                        spec["available_end_exclusive"] if spec["static"] else None)
                    and row["point_buffer_m"] == regions[rid]["buffer_m"]
                    and row["crs"] == plan["crs"], "Record metadata mismatch")
            # Also rejects JSON NaN/Infinity; missing values remain null, never zero-filled.
            digest(row)
            job_ids[expected_id] = job["job_id"]
        saved_rows.extend(saved["records"])
    require(rows == saved_rows, "Merged JSONL differs from job checkpoints")
    require(len(job_ids) == len(rows) == manifest["record_count"]
            == len(regions) * len(plan["jobs"]), "Duplicate IDs or record count mismatch")
    require(manifest["completed_jobs"] == len(plan["jobs"]), "Job count mismatch")
    with (run / "environmental-features.csv").open(encoding="utf-8-sig", newline="") as stream:
        csv_rows = list(csv.DictReader(stream))
    require([(r["region_id"], r["source"], r["start"], r["status"]) for r in csv_rows]
            == [(r["region_id"], r["source"], r["start"] or "", r["status"]) for r in rows],
            "CSV and JSONL keys differ")
    run_id = digest({"plan": plan["plan_sha256"], "code": manifest["code_sha256"],
                     "outputs": outputs})
    return {"plan": plan, "manifest": manifest, "rows": rows, "features": features,
            "anchors": anchors, "job_ids": job_ids, "run_id": run_id}


def local_dsn(env_file):
    from psycopg.conninfo import conninfo_to_dict

    from stac_bot.data import load_db_env, settings

    if env_file:
        require(env_file.is_file(), "Environment file not found: " + str(env_file.resolve()))
        load_db_env(env_file)
    dsn, schema = settings()
    require(schema == "public", "This additive schema targets public only")
    parts = conninfo_to_dict(dsn)
    host = parts.get("host", os.getenv("PGHOST", ""))
    require(host in {"localhost", "127.0.0.1", "::1"},
            "Explicit localhost/127.0.0.1/::1 database host required")
    require(not parts.get("service") and not os.getenv("PGSERVICE"),
            "Connection service overrides are not supported")
    require(not parts.get("hostaddr") or parts["hostaddr"] in {"127.0.0.1", "::1"},
            "Remote hostaddr is not permitted")
    require(not os.getenv("PGHOSTADDR") or os.environ["PGHOSTADDR"] in {"127.0.0.1", "::1"},
            "Remote PGHOSTADDR is not permitted")
    return dsn


def import_bundle(bundle, dsn, apply_schema=False, *, validate_live=None):
    import psycopg
    from psycopg.types.json import Jsonb

    plan, manifest, run_id = bundle["plan"], bundle["manifest"], bundle["run_id"]
    boundary = plan["vietnam_boundary"]
    bh = boundary["geometry_sha256"]
    with psycopg.connect(dsn, connect_timeout=7) as conn:
        conn.execute("SET LOCAL search_path = public, pg_catalog")
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute("SET LOCAL statement_timeout = '120s'")
        conn.execute("SELECT pg_advisory_xact_lock(784320126)")
        if apply_schema:
            conn.execute(Path(__file__).with_name("create_schema.sql").read_text(encoding="utf-8"))
        if validate_live:
            validate_live(conn, plan)
            conn.execute(Path(__file__).with_name("quality_schema.sql").read_text(encoding="utf-8"))
        # Source coordinates must still match the live operational rows. Missing/stale
        # anchors abort the entire transaction, including schema creation when requested.
        for rid, key in bundle["anchors"].items():
            row = conn.execute("""SELECT longitude, latitude, has_geospatial_issue
                FROM public.gbif_occurrences WHERE gbif_occurrence_key = %s FOR SHARE""",
                               (key,)).fetchone()
            require(row is not None, "Missing operational GBIF anchor: " + str(key))
            point = bundle["features"][rid]["geometry"]["coordinates"]
            require(not row[2] and all(isinstance(v, (int, float)) and math.isfinite(v)
                    for v in row[:2]) and all(abs(a - b) <= 1e-6
                    for a, b in zip(row[:2], point, strict=True)),
                    "Stale or flagged operational GBIF anchor: " + str(key))
        existing = conn.execute("SELECT manifest FROM public.gee_runs WHERE run_id=%s",
                                (run_id,)).fetchone()
        if existing:
            require(existing[0] == manifest, "Existing run metadata differs")
            # Do not silently accept a previously deleted/changed observation.
            persisted = conn.execute("""SELECT raw_record FROM public.gee_observations
                                        WHERE run_id=%s""", (run_id,)).fetchall()
            require({r[0]["evidence_id"]: r[0] for r in persisted}
                    == {r["evidence_id"]: r for r in bundle["rows"]},
                    "Existing run observations differ; no overwrite performed")
            region_count = conn.execute(
                "SELECT count(*) FROM public.gee_run_regions WHERE run_id=%s",
                (run_id,)).fetchone()[0]
            require(region_count == len(plan["regions"]), "Existing run region links differ")
            for region in plan["regions"]:
                rid = region["region_id"]
                if rid in bundle["anchors"]:
                    linked = conn.execute("""SELECT 1 FROM public.gee_region_occurrences
                        WHERE region_key=%s AND gbif_occurrence_key=%s""",
                        (region_key(region, bh), bundle["anchors"][rid])).fetchone()
                    require(linked is not None, "Existing run occurrence link is missing")
            return {"status": "already_imported", "run_id": run_id,
                    "records": len(persisted)}
        for source, spec in plan["sources"].items():
            conn.execute("""INSERT INTO public.gee_sources
                (source_id,asset_id,catalog_url,definition) VALUES (%s,%s,%s,%s)
                ON CONFLICT (source_id) DO NOTHING""",
                         (source, spec["asset_id"], spec["catalog_url"], Jsonb(spec)))
            actual = conn.execute("SELECT asset_id FROM public.gee_sources WHERE source_id=%s",
                                  (source,)).fetchone()[0]
            require(actual == spec["asset_id"], "Source identity conflict")
        conn.execute("""INSERT INTO public.gee_boundaries
            (boundary_sha256,country_code,source,geometry_json,boundary_geom)
            VALUES (%s,'VN',%s,%s,ST_Multi(ST_CollectionExtract(ST_MakeValid(
              ST_UnaryUnion(ST_SetSRID(ST_GeomFromGeoJSON(%s),4326))),3)))
            ON CONFLICT (boundary_sha256) DO NOTHING""",
                     (bh, boundary["source"], Jsonb(boundary["geometry"]),
                      json.dumps(boundary["geometry"])))
        conn.execute("""INSERT INTO public.gee_runs
            (run_id,plan_sha256,code_sha256,analysis_start,analysis_end,
             completed_jobs,record_count,finished_at,plan,manifest)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (run_id, plan["plan_sha256"], manifest["code_sha256"],
                      plan["analysis_start"], plan["analysis_end_exclusive"],
                      manifest["completed_jobs"], manifest["record_count"],
                      manifest["finished_at"], Jsonb(plan), Jsonb(manifest)))
        keys = {}
        for region in plan["regions"]:
            rid, rk = region["region_id"], region_key(region, bh)
            keys[rid] = rk
            aoi = region.get("aoi_geometry")
            conn.execute("""WITH input AS (
                SELECT ST_SetSRID(ST_GeomFromGeoJSON(%s),4326) AS geom
              ), clipped AS (
                SELECT input.geom, COALESCE(ST_SetSRID(ST_GeomFromGeoJSON(%s),4326),
                  ST_Multi(ST_CollectionExtract(ST_MakeValid(
                  ST_Intersection(CASE WHEN %s::double precision IS NULL THEN input.geom
                    ELSE ST_Buffer(input.geom::geography,%s)::geometry END,
                    b.boundary_geom)),3))) AS aoi
                FROM input, public.gee_boundaries b WHERE b.boundary_sha256=%s
              ) INSERT INTO public.gee_regions
              (region_key,source_region_id,boundary_sha256,geometry_json,buffer_m,
               input_geom,aoi_geom,geometry_method)
              SELECT %s,%s,%s,%s,%s,geom,aoi,%s
              FROM clipped ON CONFLICT (region_key) DO NOTHING""",
                         (json.dumps(region["geometry"]), json.dumps(aoi) if aoi else None,
                          region["buffer_m"], region["buffer_m"], bh, rk, rid, bh,
                          Jsonb(region["geometry"]), region["buffer_m"],
                          "Vietnam-clipped footprint sent to GEE" if aoi else
                          "PostGIS reconstruction clipped to Vietnam; not exact GEE AOI geometry"))
            covered = conn.execute("""SELECT ST_CoveredBy(r.aoi_geom,b.boundary_geom)
                FROM public.gee_regions r JOIN public.gee_boundaries b
                ON b.boundary_sha256=r.boundary_sha256 WHERE r.region_key=%s""", (rk,)).fetchone()
            require(covered and covered[0], "AOI reconstruction outside Vietnam")
            conn.execute("""INSERT INTO public.gee_run_regions
                (run_id,region_key,input_properties) VALUES (%s,%s,%s)""",
                         (run_id, rk, Jsonb(bundle["features"][rid]["properties"])))
            if rid in bundle["anchors"]:
                conn.execute("""INSERT INTO public.gee_region_occurrences
                    (region_key,gbif_occurrence_key) VALUES (%s,%s) ON CONFLICT DO NOTHING""",
                             (rk, bundle["anchors"][rid]))
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO public.gee_observations
                (run_id,evidence_id,region_key,source_id,job_id,period_start,period_end,
                 static_reference,reference_start,reference_end,status,scale_m,gee_area_m2,
                 statistics,valid_pixel_fraction,units,imagery,method,retrieved_at,raw_record)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                [(run_id, r["evidence_id"], keys[r["region_id"]], r["source"],
                  bundle["job_ids"][r["evidence_id"]], r["start"], r["end_exclusive"],
                  r["static_reference"], r["reference_start"], r["reference_end_exclusive"],
                  r["status"], r["scale_m"], r["vietnam_area_m2"], Jsonb(r["statistics"]),
                  Jsonb(r["valid_pixel_fraction"]), Jsonb(r["units"]), Jsonb(r["imagery"]),
                  r["method"], r["retrieved_at"], Jsonb(r)) for r in bundle["rows"]])
        count = conn.execute("SELECT count(*) FROM public.gee_observations WHERE run_id=%s",
                             (run_id,)).fetchone()[0]
        require(count == manifest["record_count"], "Post-import count mismatch")
    return {"status": "imported", "run_id": run_id, "records": count,
            "regions": len(keys), "occurrence_links": len(bundle["anchors"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="Completed GEE run directory")
    parser.add_argument("--regions", type=Path, required=True, help="Original exported GeoJSON")
    parser.add_argument("--env-file", type=Path, help="Existing PostgreSQL .env; never printed")
    parser.add_argument("--apply-schema", action="store_true", help="Create additive gee_* tables")
    parser.add_argument("--execute", action="store_true", help="Permit local DB schema/data writes")
    args = parser.parse_args(argv)
    try:
        bundle = load_bundle(args.run, args.regions)
        if not args.execute:
            print(json.dumps({"status": "validated_offline", "database_accessed": False,
                              "run_id": bundle["run_id"], "sources": len(bundle["plan"]["sources"]),
                              "regions": len(bundle["plan"]["regions"]),
                              "occurrence_links": len(bundle["anchors"]),
                              "records": len(bundle["rows"]),
                              "record_statuses": dict(Counter(r["status"] for r in bundle["rows"]))},
                             indent=2))
        else:
            result = import_bundle(bundle, local_dsn(args.env_file), args.apply_schema)
            print(json.dumps(result, indent=2))
        return 0
    except BundleValidationError as error:
        print(f"Validation failed: {error}. No database changes committed.", file=sys.stderr)
        return 1
    except FileNotFoundError as error:
        missing = str(Path(error.filename).resolve()) if error.filename else "required input file"
        print(f"File not found: {missing}. No database changes committed.", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, OSError) as error:
        # Validation messages here contain identifiers, never DB connection strings.
        if not args.execute:
            print(f"Validation failed ({type(error).__name__}): {error}", file=sys.stderr)
        else:
            print(f"Import failed ({type(error).__name__}). No partial transaction committed. "
                  "Check local DB configuration, schema and anchor consistency.", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 -- do not expose DSN/credentials in remote errors
        state = getattr(error, "sqlstate", None)
        print(f"Import failed ({type(error).__name__}, SQLSTATE={state}). "
              "No partial transaction committed. Check local connection, PostGIS, "
              "public.gbif_occurrences and DDL/INSERT permissions.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
