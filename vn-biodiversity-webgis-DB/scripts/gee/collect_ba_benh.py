"""Collect one complete month of GEE observations around Bá bệnh records in Vietnam."""

import argparse
from collections import Counter
from datetime import date, datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

import psycopg

from import_gee import BundleValidationError, digest, import_bundle, local_dsn, read_json, require, sha

KIND = "stac-ba-benh-gee-v1"
TABLE = "plant_db_vn"
SPECIES = "PLANT-VN-00070"
VN_BOUNDARY = "fa152d5f32d59c493606da1505ce3912553cf3c679a811a0cf0d140da35a16ea"
BUFFER_M = 500
CHUNK_SIZE = 12
NDVI = "sentinel2"
HUMIDITY = "era5_land_hourly_rh"
SOURCES = {
    NDVI: {
        "asset_id": "COPERNICUS/S2_SR_HARMONIZED",
        "scale_m": 10,
        "method": "sentinel2_scl_clear_monthly_median_ndvi_aoi_mean_v1",
        "variable": "ndvi",
        "unit": "1",
    },
    HUMIDITY: {
        "asset_id": "ECMWF/ERA5_LAND/HOURLY",
        "scale_m": 11132,
        "method": "era5_land_hourly_2m_relative_humidity_at_anchor_v1",
        "variable": "relative_humidity_pct",
        "unit": "%",
    },
}
for spec in SOURCES.values():
    spec["catalog_url"] = "https://developers.google.com/earth-engine/datasets/catalog/" + spec["asset_id"].replace("/", "_")


def atomic_json(path, value):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.close()
            os.replace(tmp, path)
        finally:
            stream.close()
            tmp.unlink(missing_ok=True)


def month_period(month):
    require(bool(re.fullmatch(r"\d{4}-\d{2}", month)), "Use --month YYYY-MM")
    try:
        first = date.fromisoformat(month + "-01")
    except ValueError as exc:
        raise BundleValidationError("Invalid calendar month") from exc
    require(date(2017, 4, 1) <= first < datetime.now(timezone.utc).date().replace(day=1),
            "Choose a finished month from 2017-04 onward")
    end = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, end


def snapshot(conn):
    """Use the same stored Vietnam boundary as the project's existing GEE runs."""
    row = conn.execute("""SELECT source,geometry_json FROM public.gee_boundaries
        WHERE boundary_sha256=%s AND country_code='VN'""", (VN_BOUNDARY,)).fetchone()
    require(row is not None, "The approved Vietnam boundary is missing from gee_boundaries")
    name = conn.execute("SELECT ten_latin FROM public.plant_db_vn WHERE species_id=%s", (SPECIES,)).fetchone()
    require(name and name[0].strip().casefold().startswith("eurycoma longifolia"),
            "Bá bệnh could not be verified in plant_db_vn")
    rows = conn.execute("""WITH points AS (
        SELECT DISTINCT o.gbif_occurrence_key,o.longitude,o.latitude,
               ST_SetSRID(ST_MakePoint(o.longitude,o.latitude),4326) AS geom
        FROM public.species_gbif_occurrence_matches m
        JOIN public.gbif_occurrences o USING (gbif_occurrence_key)
        WHERE m.source_table=%s AND m.species_id=%s
          AND upper(o.source_payload::jsonb->>'countryCode')='VN'
          AND o.latitude BETWEEN -90 AND 90 AND o.longitude BETWEEN -180 AND 180
          AND NOT coalesce(o.has_geospatial_issue,false)
    ), country AS (
        SELECT boundary_geom,ST_Buffer(boundary_geom,-0.00000001) AS inset
        FROM public.gee_boundaries WHERE boundary_sha256=%s AND country_code='VN'
    ), clipped AS (
        SELECT p.*,b.boundary_geom,ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Intersection(
             ST_Buffer(p.geom::geography,%s)::geometry,b.inset)),3)) AS aoi
        FROM points p JOIN country b ON ST_Covers(b.inset,p.geom)
    )
    SELECT gbif_occurrence_key,longitude,latitude,ST_AsGeoJSON(aoi,15)::jsonb,
           ST_Area(aoi::geography),ST_Covers(aoi,geom)
    FROM clipped WHERE NOT ST_IsEmpty(aoi) ORDER BY gbif_occurrence_key
    """, (TABLE, SPECIES, VN_BOUNDARY, BUFFER_M)).fetchall()
    require(0 < len(rows) <= 150 and all(r[4] > 0 and r[5] for r in rows),
            "No supported set of verified Bá bệnh locations inside Vietnam")
    regions = [
        {"region_id": f"ba-benh-gbif-{key}", "anchor": key,
         "geometry": {"type": "Point", "coordinates": [lon, lat]}, "buffer_m": BUFFER_M,
         "aoi_geometry": aoi, "area_m2": area}
        for key, lon, lat, aoi, area, _ in rows
    ]
    return {"geometry_sha256": VN_BOUNDARY, "source": row[0], "geometry": row[1]}, regions


def build_plan(dsn, month, project):
    first, end = month_period(month)
    with psycopg.connect(dsn, connect_timeout=7, options="-c default_transaction_read_only=on") as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout='30s'")
        boundary, regions = snapshot(conn)
    return {"kind": KIND, "species_id": SPECIES, "country_code": "VN", "project": project,
            "analysis_start": first.isoformat(), "analysis_end_exclusive": end.isoformat(),
            "vietnam_boundary": boundary, "regions": regions, "sources": SOURCES,
            "collector_sha256": sha(Path(__file__))}


def source_sampler(ee, plan, source):
    """Prepare one monthly image, then query it in bounded groups of regions."""
    first, end = plan["analysis_start"], plan["analysis_end_exclusive"]
    expected_hours = (date.fromisoformat(end) - date.fromisoformat(first)).days * 24
    images = ee.ImageCollection(SOURCES[source]["asset_id"]).filterDate(first, end)
    if source == NDVI:
        coords = [region["geometry"]["coordinates"] for region in plan["regions"]]
        west, south = map(min, zip(*coords))
        east, north = map(max, zip(*coords))
        images = images.filterBounds(ee.Geometry.Rectangle(
            [west - .02, south - .02, east + .02, north + .02], geodesic=False))
    else:
        images = ee.ImageCollection(
            images.select(["temperature_2m", "dewpoint_temperature_2m"]).distinct("system:time_start")
        )
    image_count = images.size().getInfo()
    require(type(image_count) is int and image_count >= 0, "Invalid Earth Engine collection size")
    if not image_count or source == HUMIDITY and image_count != expected_hours:
        status = "incomplete_month" if source == HUMIDITY else "no_images"
        return lambda regions: [(None, None, status, image_count) for _ in regions]

    if source == NDVI:
        def cloud_masked_ndvi(image):
            scl = image.select("SCL")
            clear = scl.eq(4).Or(scl.eq(5)).Or(scl.eq(6))
            return image.normalizedDifference(["B8", "B4"]).rename("ndvi").updateMask(clear)

        median = images.map(cloud_masked_ndvi).median()
        surface = median.addBands(median.mask().unmask(0, False).rename("valid"))
        reducer = ee.Reducer.mean().combine(ee.Reducer.mean(), sharedInputs=False)
        geometry_field = "aoi_geometry"
        reduction = {"crs": "EPSG:6933", "scale": 10, "tileScale": 2}
    else:
        def hourly_rh(image):
            temperature = image.select("temperature_2m")
            dewpoint = image.select("dewpoint_temperature_2m")
            # ECMWF saturation over water. The common reference pressure cancels.
            def exponent(t):
                return t.subtract(273.16).multiply(17.502).divide(t.subtract(32.19))

            return exponent(dewpoint).subtract(exponent(temperature)).exp().multiply(100).clamp(0, 100).rename("rh")

        hours = images.map(hourly_rh)
        counts = hours.count().unmask(0, False)
        surface = hours.mean().updateMask(counts.eq(expected_hours)).addBands(counts.rename("valid_hours"))
        reducer = ee.Reducer.first().combine(ee.Reducer.first(), sharedInputs=False)
        geometry_field = "geometry"
        projection = ee.Image(images.first()).select("temperature_2m").projection()
        reduction = {"crs": projection, "tileScale": 2}

    def sample(regions):
        features = []
        for index, region in enumerate(regions):
            geo = region[geometry_field]
            geom = (ee.Geometry.Point(geo["coordinates"]) if source == HUMIDITY else
                    ee.Geometry.MultiPolygon(geo["coordinates"], proj="EPSG:4326", geodesic=False))
            features.append(ee.Feature(geom, {"row": index}))
        output = surface.reduceRegions(
            collection=ee.FeatureCollection(features),
            reducer=reducer.setOutputs(["value", "support"]), **reduction,
        ).map(lambda feature: feature.setGeometry(None)).getInfo()
        props = [feature["properties"] for feature in output["features"]]
        require(sorted(p["row"] for p in props) == list(range(len(regions))),
                "Earth Engine result does not match the requested batch")
        results = []
        for p in sorted(props, key=lambda p: p["row"]):
            value, support = p.get("value"), p.get("support")
            fraction = support if source == NDVI else None
            sufficient = (support is not None and support > 0 if source == NDVI
                          else support == expected_hours)
            if value is None or not sufficient:
                results.append((None, fraction, "no_valid_pixels", image_count))
            else:
                results.append((value, fraction, "ok", image_count))
        return results

    return sample


def plan_jobs(plan):
    indices = range(0, len(plan["regions"]), CHUNK_SIZE)
    for source in SOURCES:
        for offset in indices:
            yield source, f"{source}-{offset // CHUNK_SIZE + 1:02d}", plan["regions"][offset:offset + CHUNK_SIZE]


def validate_sample(source, row, plan):
    value, fraction, status, images = row
    low, high = (-1, 1) if source == NDVI else (0, 100)
    require(type(images) is int and images >= 0, "Invalid image count")
    valid_value = type(value) in (int, float) and math.isfinite(value) and low <= value <= high
    require((status == "ok" and valid_value and images > 0) or
            (status in {"no_valid_pixels", "incomplete_month", "no_images"} and value is None),
            "Invalid environmental value or availability")
    expected_hours = (date.fromisoformat(plan["analysis_end_exclusive"]) -
                      date.fromisoformat(plan["analysis_start"])).days * 24
    if source == HUMIDITY:
        require(fraction is None and (images == expected_hours) == (status != "incomplete_month")
                and status != "no_images", "Invalid ERA5-Land hourly support")
    else:
        require(status != "incomplete_month" and (status == "no_images") == (images == 0) and
                (fraction is None or type(fraction) in (float, int) and 0 <= fraction <= 1) and
                (status != "ok" or fraction is not None and fraction > 0), "Invalid Sentinel-2 pixel support")


def rows_from_batch(plan, plan_hash, source, job, regions, samples, retrieved):
    require(len(samples) == len(regions), "Batch sample count differs from plan")
    spec = SOURCES[source]
    variable = spec["variable"]
    rows = []
    for region, sample in zip(regions, samples, strict=True):
        validate_sample(source, sample, plan)
        value, fraction, status, image_count = sample
        rows.append({"evidence_id": digest([plan_hash, job, region["region_id"]]),
                     "region_id": region["region_id"], "source": source, "country_code": "VN",
                     "start": plan["analysis_start"], "end_exclusive": plan["analysis_end_exclusive"],
                     "static_reference": False, "reference_start": None, "reference_end_exclusive": None,
                     "scale_m": spec["scale_m"], "vietnam_area_m2": region["area_m2"],
                     "status": status, "statistics": {f"{variable}_mean": value},
                     "units": {variable: spec["unit"]}, "valid_pixel_fraction": {variable: fraction},
                     "imagery": {"asset_id": spec["asset_id"], "request_collection_size": image_count},
                     "method": spec["method"], "catalog_url": spec["catalog_url"], "retrieved_at": retrieved})
    return rows


def checked_bundle(output):
    plan = read_json(output / "plan.json")
    manifest = read_json(output / "manifest.json")
    require(not (output / ".collect.lock").exists(), "Collection is still locked")
    require(plan["kind"] == KIND and plan["species_id"] == SPECIES and plan["sources"] == SOURCES
            and plan["country_code"] == "VN" and plan["vietnam_boundary"]["geometry_sha256"] == VN_BOUNDARY,
            "Unexpected plan scope or source definitions")
    plan_hash = digest(plan)
    require(manifest["status"] == "completed" and manifest["plan_sha256"] == plan_hash
            and manifest["code_sha256"] == plan["collector_sha256"], "Manifest does not match the plan")
    rows, job_ids, hashes = [], {}, {}
    for source, job, regions in plan_jobs(plan):
        path = output / f"{job}.json"
        saved = read_json(path)
        require(saved["plan_sha256"] == plan_hash, f"Batch {job} belongs to another plan")
        batch = rows_from_batch(plan, plan_hash, source, job, regions, saved["samples"], saved["retrieved_at"])
        hashes[path.name] = sha(path)
        rows.extend(batch)
        job_ids.update({row["evidence_id"]: job for row in batch})
    require(hashes == manifest["output_sha256"] and len(rows) == manifest["record_count"] == len(job_ids)
            and len(hashes) == manifest["completed_jobs"], "Incomplete or changed collection outputs")
    features = {r["region_id"]: {"properties": {"gbif_occurrence_key": r["anchor"], "species_id": SPECIES},
                                 "geometry": r["geometry"]} for r in plan["regions"]}
    anchors = {r["region_id"]: r["anchor"] for r in plan["regions"]}
    require(len(features) == len(plan["regions"]) == len(set(anchors.values())), "Duplicate anchors")
    return {"plan": {**plan, "plan_sha256": plan_hash}, "manifest": manifest, "rows": rows,
            "run_id": digest([plan_hash, hashes]), "features": features, "anchors": anchors, "job_ids": job_ids}


def validate_live(conn, plan):
    boundary, regions = snapshot(conn)
    require(boundary == plan["vietnam_boundary"] and regions == plan["regions"],
            "Operational occurrence or Vietnam geometry changed. Collect a fresh snapshot.")


def collect(output, plan, resume, initialize, sampler=source_sampler):
    output.mkdir(parents=True, exist_ok=resume)
    lock = output / ".collect.lock"
    with lock.open("x"):
        pass
    try:
        plan_path = output / "plan.json"
        if plan_path.exists():
            require(resume and read_json(plan_path) == plan, "Plan changed. Choose a new run directory.")
        else:
            atomic_json(plan_path, plan)
        if (output / "manifest.json").exists():
            return
        engine = None
        samplers, hashes = {}, {}
        plan_hash = digest(plan)
        count = 0
        for source, job, regions in plan_jobs(plan):
            path = output / f"{job}.json"
            if path.exists():
                saved = read_json(path)
                require(saved["plan_sha256"] == plan_hash and digest(saved["samples"]) == saved["samples_sha256"],
                        f"Batch {job} is changed or belongs to another run")
                samples = saved["samples"]
            else:
                print(f"[GEE] {job} · {len(regions)} vùng", flush=True)
                if engine is None:
                    engine = initialize(plan["project"])
                if source not in samplers:
                    samplers[source] = sampler(engine, plan, source)
                samples = samplers[source](regions)
                for sample in samples:
                    validate_sample(source, sample, plan)
                require(len(samples) == len(regions), "Batch sample count differs from plan")
                atomic_json(path, {"plan_sha256": plan_hash, "samples_sha256": digest(samples),
                                   "retrieved_at": datetime.now(timezone.utc).isoformat(), "samples": samples})
            count += len(samples)
            hashes[path.name] = sha(path)
        atomic_json(output / "manifest.json", {
            "status": "completed", "plan_sha256": plan_hash, "code_sha256": plan["collector_sha256"],
            "record_count": count, "completed_jobs": len(hashes), "output_sha256": hashes,
            "finished_at": datetime.now(timezone.utc).isoformat(),
        })
    finally:
        lock.unlink()


def initialize(project):
    import ee

    ee.Initialize(project=project)
    ee.data.setDeadline(300000)
    return ee


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("collect", "check", "import"):
        entry = sub.add_parser(command)
        entry.add_argument("--run", type=Path, required=True)
        if command != "check":
            entry.add_argument("--env-file", type=Path, required=True)
            entry.add_argument("--execute", action="store_true", required=True)
        if command == "collect":
            entry.add_argument("--project", required=True)
            entry.add_argument("--month", required=True)
            entry.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "collect":
            plan = build_plan(local_dsn(args.env_file), args.month, args.project)
            print(json.dumps({"month": args.month, "country": "VN", "regions": len(plan["regions"]),
                              "buffer_m": BUFFER_M}), flush=True)
            collect(args.run, plan, args.resume, initialize)
        bundle = checked_bundle(args.run)
        availability = Counter((r["source"], r["status"]) for r in bundle["rows"])
        result = {"status": "verified", "run_id": bundle["run_id"], "regions": len(bundle["anchors"]),
                  "availability": [{"source": source, "status": status, "count": count}
                                   for (source, status), count in sorted(availability.items())]}
        if args.command == "import":
            require(any(r["status"] == "ok" for r in bundle["rows"]), "No valid measurements to import")
            result.update(import_bundle(bundle, local_dsn(args.env_file), validate_live=validate_live))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except BundleValidationError as exc:
        parser.exit(1, f"{exc}\n")
    except Exception as exc:
        parser.exit(1, f"{args.command} failed ({type(exc).__name__}). "
                       "Completed batches stay on disk. Check Earth Engine auth/project/quota or local inputs.\n")


if __name__ == "__main__":
    main()
