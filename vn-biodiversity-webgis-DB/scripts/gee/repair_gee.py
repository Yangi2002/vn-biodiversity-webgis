"""Explicit ERA5 native-grid recovery; quality views do not impute missing values.

fetch-era5 --execute calls GEE, saving resumable local checkpoints.
import-era5 --execute imports verified recoveries without changing original observations.
install-quality --execute creates a variable-level quality view in local PostgreSQL.
consolidate-era5 --execute moves the legacy recovery table into observations, then drops it.
Without --execute, all commands are offline previews. Use LLM-Training .venv Python.
"""

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_gee import digest, load_bundle, local_dsn, read_json, require, sha

METHOD = "era5_native_pixel_at_occurrence_v1"
BANDS = {"air_temperature_c": (-100, 70), "soil_temperature_0_7cm_c": (-100, 90),
         "soil_water_0_7cm": (0, 1), "precipitation_mm": (0, 10000)}


def targets(bundle):
    return [r for r in bundle["rows"] if r["source"] == "era5_land"
            and r["status"] == "no_valid_pixels"
            and r["statistics"].get("reference_count") == 0]


def sample_month(client, plan, rows):
    """Explicit point sampling on ERA5's native projection, retaining per-band masks."""
    ee = client.ee
    regions = {r["region_id"]: r for r in plan["regions"]}
    for row in rows:
        require(regions[row["region_id"]]["geometry"]["type"] == "Point",
                "Native-point recovery requires occurrence point geometry")
    points = ee.FeatureCollection([ee.Feature(
        client._geometry(regions[r["region_id"]]["geometry"]), {"region_id": r["region_id"]})
        for r in rows])
    collection = ee.ImageCollection(plan["sources"]["era5_land"]["asset_id"]).filterDate(
        rows[0]["start"], rows[0]["end_exclusive"])
    require(collection.size().getInfo() == 1, "Expected exactly one ERA5 monthly image")
    original = ee.Image(collection.first())
    projection = original.select("temperature_2m").projection()
    image = client._prepare("era5_land", original)
    # Zero is only an internal transport placeholder alongside an explicit mask.
    # decode_sample restores masked values to None, preserving genuine zero rainfall.
    packed = ee.Image.cat([image.select(band).unmask(0, sameFootprint=False).addBands(
        image.select(band).mask().rename("valid_" + band).unmask(0, sameFootprint=False))
        for band in BANDS])
    result = packed.sampleRegions(collection=points, properties=["region_id"],
        projection=projection, tileScale=4, geometries=True).getInfo()["features"]
    require(Counter(f["properties"]["region_id"] for f in result)
            == Counter(r["region_id"] for r in rows), "Incomplete or duplicate point samples")
    meta = {"image_id": original.id().getInfo(), "native_projection": projection.getInfo(),
            "nominal_scale_m": projection.nominalScale().getInfo()}
    by_region = {f["properties"]["region_id"]: f for f in result}
    return [decode_sample(r, by_region[r["region_id"]], regions[r["region_id"]], meta)
            for r in rows]


def decode_sample(parent, feature, region, imagery):
    values = {}
    props = feature["properties"]
    for band, (lo, hi) in BANDS.items():
        value = props.get(band) if props.get("valid_" + band, 0) > 0 else None
        require(value is None or (isinstance(value, (int, float)) and math.isfinite(value)
                                  and lo <= value <= hi), "Invalid recovered ERA5 value")
        values[band] = value
    n = sum(v is not None for v in values.values())
    return {"evidence_id": parent["evidence_id"], "region_id": parent["region_id"],
            "country_code": "VN", "method": METHOD,
            "start": parent["start"], "end_exclusive": parent["end_exclusive"],
            "sample_point": region["geometry"], "sample_pixel_center": feature.get("geometry"),
            "spatial_support": "native_grid_pixel_at_occurrence; not 500m AOI mean",
            "values": values, "units": {k: parent["units"][k] for k in BANDS},
            "status": "recovered" if n == len(BANDS) else "partial" if n else "still_missing",
            "imagery": imagery, "retrieved_at": datetime.now(UTC).isoformat()}


def atomic_json(path, value):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
                    encoding="utf-8")
    temp.replace(path)


def fetch(bundle, output, project, resume=False):
    from biodiversity_ai.geoai.gee.collect import code_hash
    from biodiversity_ai.geoai.gee.engine import EarthEngineClient

    request = {"base_run_id": bundle["run_id"], "method": METHOD,
               "script_sha256": sha(Path(__file__)), "project": project,
               "engine_code_sha256": code_hash(),
               "evidence_ids": sorted(r["evidence_id"] for r in targets(bundle))}
    require(request["evidence_ids"], "No eligible ERA5 gaps in this run")
    require(not output.exists() or resume, "Output exists; choose a new path or --resume")
    if output.exists():
        require(read_json(output / "request.json") == request, "Resume request/code mismatch")
    output.mkdir(parents=True, exist_ok=True)
    lock = output / ".fetch.lock"
    with lock.open("x", encoding="utf-8"):
        pass
    try:
        atomic_json(output / "request.json", request)
        months = defaultdict(list)
        for row in targets(bundle):
            months[row["start"]].append(row)
        client, records = None, []
        for month, rows in sorted(months.items()):
            path = output / (month + ".json")
            if path.exists():
                saved = read_json(path)
                require(saved["request_sha256"] == digest(request)
                        and saved["records_sha256"] == digest(saved["records"]),
                        "Recovery checkpoint checksum mismatch")
                require(Counter(r["evidence_id"] for r in saved["records"])
                        == Counter(r["evidence_id"] for r in rows),
                        "Recovery checkpoint targets mismatch")
                current = saved["records"]
            else:
                if client is None:
                    client = EarthEngineClient(project)
                current = sample_month(client, bundle["plan"], rows)
                atomic_json(path, {"request_sha256": digest(request), "records": current,
                                   "records_sha256": digest(current)})
            records.extend(current)
            print(f"ERA5 recovery {month}: {len(current)} targets", flush=True)
        payload = {"schema_version": "stac-gee-era5-recovery-v1", "request": request,
                   "records": records}
        payload["payload_sha256"] = digest(payload)
        atomic_json(output / "recoveries.json", payload)
        return {"status": "fetched", "file": str(output / "recoveries.json"),
                "records": len(records), "quality": dict(Counter(r["status"] for r in records))}
    finally:
        lock.unlink(missing_ok=True)


def validate_recovery(bundle, payload):
    require(payload.get("schema_version") == "stac-gee-era5-recovery-v1",
            "Unsupported recovery schema")
    require(payload["payload_sha256"] == digest(
        {k: v for k, v in payload.items() if k != "payload_sha256"}), "Recovery checksum mismatch")
    require(payload["request"]["base_run_id"] == bundle["run_id"]
            and payload["request"]["method"] == METHOD, "Recovery parent/method mismatch")
    expected = {r["evidence_id"]: r for r in targets(bundle)}
    require(Counter(r["evidence_id"] for r in payload["records"])
            == Counter({k: 1 for k in expected}), "Recovery targets mismatch")
    regions = {r["region_id"]: r for r in bundle["plan"]["regions"]}
    for r in payload["records"]:
        parent = expected[r["evidence_id"]]
        require(r["country_code"] == "VN" and r["method"] == METHOD
                and r["region_id"] == parent["region_id"] and r["start"] == parent["start"]
                and r["end_exclusive"] == parent["end_exclusive"]
                and r["sample_point"] == regions[r["region_id"]]["geometry"]
                and r["units"] == {k: parent["units"][k] for k in BANDS},
                "Recovery provenance mismatch")
        require(set(r["values"]) == set(BANDS), "Recovery variables mismatch")
        for band, v in r["values"].items():
            lo, hi = BANDS[band]
            require(v is None or (isinstance(v, (int, float)) and math.isfinite(v)
                                   and lo <= v <= hi), "Invalid recovery value")
        n = sum(v is not None for v in r["values"].values())
        require(r["status"] == ("recovered" if n == 4 else "partial" if n else "still_missing"),
                "Recovery status mismatch")
    return payload["records"]


def store_supplement(conn, wrapper):
    """Append once; fail on conflicting IDs rather than replacing evidence."""
    from psycopg.types.json import Jsonb

    conn.execute("""UPDATE public.gee_observations SET
        supplemental_evidence=supplemental_evidence || %s::jsonb
        WHERE run_id=%s AND evidence_id=%s
          AND NOT supplemental_evidence @> %s::jsonb""",
        (Jsonb([wrapper]), wrapper["run_id"], wrapper["evidence_id"],
         Jsonb([{"recovery_id": wrapper["recovery_id"]}])))
    preserved = conn.execute("""SELECT supplemental_evidence @> %s::jsonb
        FROM public.gee_observations WHERE run_id=%s AND evidence_id=%s""",
        (Jsonb([wrapper]), wrapper["run_id"], wrapper["evidence_id"])).fetchone()
    require(preserved and preserved[0], "Supplement missing or conflicting; transaction rolled back")


def consolidate_legacy(conn):
    exists = conn.execute("SELECT to_regclass('public.gee_era5_recoveries')").fetchone()[0]
    if not exists:
        return 0
    # Lock against concurrent legacy writers throughout copying and verification.
    conn.execute("LOCK TABLE public.gee_era5_recoveries IN ACCESS EXCLUSIVE MODE")
    saved = conn.execute("""SELECT recovery_id,run_id,evidence_id,method,status,
        retrieved_at,payload FROM public.gee_era5_recoveries""").fetchall()
    for row in saved:
        wrapper = dict(zip(("recovery_id", "run_id", "evidence_id", "method", "status",
                            "retrieved_at", "payload"), row, strict=True))
        wrapper["retrieved_at"] = wrapper["retrieved_at"].isoformat()
        store_supplement(conn, wrapper)
    # The quality view has already been repointed by quality_schema.sql.
    # No CASCADE: any unknown dependency aborts and rolls back the entire operation.
    conn.execute("DROP TABLE public.gee_era5_recoveries")
    return len(saved)


def apply_quality(bundle, env_file, payload=None, consolidate=False):
    import psycopg

    rows = validate_recovery(bundle, payload) if payload else []
    with psycopg.connect(local_dsn(env_file), connect_timeout=7) as conn:
        conn.execute("SET LOCAL statement_timeout='120s'")
        conn.execute("SET LOCAL lock_timeout='10s'")
        conn.execute("SELECT pg_advisory_xact_lock(784320126)")
        parent = conn.execute("SELECT manifest FROM public.gee_runs WHERE run_id=%s",
                              (bundle["run_id"],)).fetchone()
        require(parent and parent[0] == bundle["manifest"], "DB parent run differs from files")
        comparison_sql = """SELECT run_id,evidence_id,variable,value,availability,missing_reason,
            spatial_support,recovery_id,recovery_provenance FROM public.gee_environmental_values
            ORDER BY run_id,evidence_id,variable"""
        before_values = None
        if consolidate:
            view_exists = conn.execute(
                "SELECT to_regclass('public.gee_environmental_values')").fetchone()[0]
            if view_exists:
                before_values = conn.execute(comparison_sql).fetchall()
        if not consolidate:
            legacy = conn.execute(
                "SELECT to_regclass('public.gee_era5_recoveries')").fetchone()[0]
            require(not legacy, "Run consolidate-era5 first to preserve the legacy recovery table")
        conn.execute(Path(__file__).with_name("quality_schema.sql").read_text(encoding="utf-8"))
        migrated = consolidate_legacy(conn) if consolidate else 0
        if before_values is not None:
            require(conn.execute(comparison_sql).fetchall() == before_values,
                    "Effective values changed during consolidation; transaction rolled back")
        expected = {r["evidence_id"]: r for r in targets(bundle)}
        for row in rows:
            original = conn.execute("""SELECT raw_record FROM public.gee_observations
                WHERE run_id=%s AND evidence_id=%s FOR SHARE""",
                (bundle["run_id"], row["evidence_id"])).fetchone()
            require(original and original[0] == expected[row["evidence_id"]],
                    "DB observation differs from original recovery target")
            recovery_id = digest({"run_id": bundle["run_id"], "record": row})
            store_supplement(conn, {"recovery_id": recovery_id, "run_id": bundle["run_id"],
                "evidence_id": row["evidence_id"], "method": METHOD, "status": row["status"],
                "retrieved_at": row["retrieved_at"], "payload": row})
        quality = conn.execute("""SELECT source_id,availability,count(*)
            FROM public.gee_environmental_values WHERE run_id=%s
            GROUP BY source_id,availability ORDER BY source_id,availability""",
            (bundle["run_id"],)).fetchall()
    return {"status": "quality_ready", "recovery_records_processed": len(rows),
            "legacy_records_consolidated": migrated,
            "variables_by_availability": quality}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["install-quality", "fetch-era5", "import-era5",
                                            "consolidate-era5"])
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--regions", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--project")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    try:
        bundle = load_bundle(args.run, args.regions)
        payload = None
        if args.command == "import-era5":
            require(args.file is not None, "Provide --file recoveries.json")
            payload = read_json(args.file)
            validate_recovery(bundle, payload)
        if args.command == "fetch-era5":
            require(args.output is not None, "Provide a new --output directory")
            require(args.project and args.project != "YOUR_GEE_PROJECT_ID", "Provide real --project")
        if not args.execute:
            result = {"status": "offline_preview", "database_accessed": False,
                      "gee_accessed": False, "era5_targets": len(targets(bundle)),
                      "original_records_unchanged": len(bundle["rows"])}
        elif args.command == "fetch-era5":
            result = fetch(bundle, args.output, args.project, args.resume)
        else:
            result = apply_quality(bundle, args.env_file, payload,
                                   consolidate=args.command == "consolidate-era5")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ValueError as error:
        # Only our explicit validation messages are printed; all external exceptions redacted.
        from import_gee import BundleValidationError
        print(str(error) if isinstance(error, BundleValidationError) else type(error).__name__,
              file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 -- never print EE/DB credential-bearing payloads
        print(f"Operation failed ({type(error).__name__}, SQLSTATE="
              f"{getattr(error, 'sqlstate', None)}). Original data unchanged. "
              "For fetch failures, retry with --resume and the same output.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
