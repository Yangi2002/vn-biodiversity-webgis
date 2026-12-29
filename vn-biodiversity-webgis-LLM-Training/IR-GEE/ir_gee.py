"""Collect, verify, import, and query Vietnam-wide Earth Engine statistics."""

import argparse
import hashlib
import json
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from gee_sources import ANALYSIS_CRS, SOURCES, finite, imagery, reduce_cells
from gee_storage import RECIPE, grid_snapshot, import_run, lookup

HERE = Path(__file__).resolve().parent
DEFAULT_ENV = HERE.parents[1] / "vn-biodiversity-webgis-API" / ".env"


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(json_bytes(value) + b"\n")
    temporary.replace(path)


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def run_lock(run):
    run.mkdir(parents=True, exist_ok=True)
    lock = run / ".collect.lock"
    try:
        with lock.open("x", encoding="utf-8") as stream:
            stream.write(now() + "\n")
    except FileExistsError as exc:
        raise ValueError(f"Thư mục có lượt thu đang chạy hoặc bị ngắt: {lock}") from exc
    try:
        yield
    finally:
        lock.unlink()


def parse_month(text):
    month = date.fromisoformat(text + "-01")
    if text != month.isoformat()[:7]:
        raise ValueError("Dùng định dạng YYYY-MM")
    return month


def next_month(month):
    return date(month.year + (month.month == 12), month.month % 12 + 1, 1)


def build_jobs(first, end):
    jobs = [
        {"id": name + "-reference", "source": name, "start": None, "end": None}
        for name, spec in SOURCES.items() if spec["reference"]
    ]
    while first < end:
        following = next_month(first)
        jobs.extend(
            {"id": name + "-" + first.isoformat()[:7], "source": name,
             "start": first.isoformat(), "end": following.isoformat()}
            for name, spec in SOURCES.items() if not spec["reference"]
        )
        first = following
    return jobs


def plan_for(args):
    first, end = parse_month(args.start), parse_month(args.end)
    current = datetime.now(timezone.utc).date().replace(day=1)
    if first < date(2017, 4, 1) or not first < end <= current:
        raise ValueError("Chọn các tháng đã kết thúc từ 2017-04, tháng đầy đủ đầu tiên của Sentinel-2")
    if not 10 <= args.cell_km <= 50 or not 1 <= args.batch_size <= 64:
        raise ValueError("--cell-km từ 10 đến 50; --batch-size từ 1 đến 64")
    config = {
        "recipe": RECIPE, "project": args.project, "cell_m": args.cell_km * 1000,
        "batch_size": args.batch_size, "analysis_start": first.isoformat(), "analysis_end_exclusive": end.isoformat(),
        "code_sha256": digest({name: sha(HERE / name) for name in ("ir_gee.py", "gee_sources.py", "gee_storage.py")}),
        "sources": SOURCES, "jobs": build_jobs(first, end),
    }
    path = args.run / "plan.json"
    if path.is_file():
        plan = read_json(path)
        verify_plan(plan)
        if any(plan[key] != value for key, value in config.items() if key != "code_sha256"):
            raise ValueError("Tham số đã đổi. Chọn thư mục --run mới để giữ provenance của lượt trước")
        if plan["code_sha256"] != config["code_sha256"]:
            if (any((args.run / "batches").glob("*.json")) or (args.run / "manifest.json").exists()
                    or (args.run / "environmental-evidence.jsonl").exists()):
                raise ValueError("Mã đã đổi sau khi có kết quả. Chọn thư mục --run mới để giữ provenance của lượt trước")
            # A plan that failed before the first saved batch can reuse its verified geometry.
            plan.pop("plan_sha256")
            plan["code_sha256"] = config["code_sha256"]
            plan["plan_sha256"] = digest(plan)
            write_json(path, plan)
        return plan
    boundary, cells, fraction = grid_snapshot(args.env_file, config["cell_m"])
    plan = {**config, "vietnam_boundary": boundary, "regions": cells, "coverage_fraction": fraction}
    plan["plan_sha256"] = digest(plan)
    write_json(path, plan)
    return plan


def verify_plan(plan):
    expected = digest({key: value for key, value in plan.items() if key != "plan_sha256"})
    if plan.get("recipe") != RECIPE or plan.get("plan_sha256") != expected:
        raise ValueError("Hash kế hoạch IR-GEE không khớp")


def batch_rows(plan, job, cells, values, period_status, scene_count):
    spec = plan["sources"][job["source"]]
    reference = spec["reference"]
    retrieved = now()
    rows = []
    for cell in cells:
        region = cell["region_id"]
        observed = values[region]
        statistics = {}
        valid_fractions = {}
        for variable in spec["units"]:
            value = finite(observed.get(variable + "_mean")) if period_status == "ok" else None
            statistics[variable + "_mean"] = value
            statistics[variable + "_min"] = finite(observed.get(variable + "_min"))
            statistics[variable + "_max"] = finite(observed.get(variable + "_max"))
            statistics[variable + "_count"] = observed.get(variable + "_count") or 0
            fraction = finite(observed.get(variable + "_valid_mean"))
            valid_fractions[variable] = None if fraction is None else max(0, min(1, fraction))
        status = period_status
        if status == "ok" and not any(value is not None for key, value in statistics.items() if key.endswith("_mean")):
            status = "no_valid_pixels"
        rows.append({
            "evidence_id": digest([plan["plan_sha256"], job["id"], region]),
            "region_id": region, "job_id": job["id"], "source": job["source"], "country_code": "VN",
            "start": job["start"], "end_exclusive": job["end"], "static_reference": bool(reference),
            "reference_start": reference[0] if reference else None,
            "reference_end_exclusive": reference[1] if reference else None,
            "status": status, "scale_m": spec["scale_m"], "vietnam_area_m2": cell["area_m2"],
            "statistics": statistics, "valid_pixel_fraction": valid_fractions, "units": spec["units"],
            "imagery": {"asset_id": spec["asset_id"], "scene_count_for_query": scene_count,
                        "analysis_grid": "native" if spec["native_grid"] else ANALYSIS_CRS},
            "method": spec["method"], "catalog_url": spec["catalog_url"], "retrieved_at": retrieved,
        })
    return rows


def batch_files(plan, job, folder):
    size = plan["batch_size"]
    regions = plan["regions"]
    for offset in range(0, len(regions), size):
        yield folder / f"{job['id']}-{offset // size:04d}.json", regions[offset:offset + size]


def checked_batch(path, plan, job, cells):
    saved = read_json(path)
    rows = saved["rows"]
    ids = [digest([plan["plan_sha256"], job["id"], cell["region_id"]]) for cell in cells]
    if (saved["sha256"] != digest(rows) or [row["evidence_id"] for row in rows] != ids
            or [row["region_id"] for row in rows] != [cell["region_id"] for cell in cells]
            or any(row["job_id"] != job["id"] for row in rows)):
        raise ValueError(f"Kết quả lô không khớp kế hoạch: {path}")
    return rows


def collect(args, plan):
    import ee

    ee.Initialize(project=args.project)
    ee.data.setDeadline(120_000)
    country = ee.Geometry(plan["vietnam_boundary"]["geometry"], proj="EPSG:4326", geodesic=False)
    extent = country.bounds(maxError=100)
    folder = args.run / "batches"
    folder.mkdir(exist_ok=True)
    print(f"{len(plan['regions'])} ô | phủ {plan['coverage_fraction']:.6%} ranh | {len(plan['jobs'])} nguồn/kỳ", flush=True)
    for index, job in enumerate(plan["jobs"], 1):
        print(f"[{index}/{len(plan['jobs'])}] {job['id']}", flush=True)
        spec = plan["sources"][job["source"]]
        shared_imagery = None
        for path, cells in batch_files(plan, job, folder):
            if path.exists():
                checked_batch(path, plan, job, cells)
                continue
            # A local extent limits the number of optical scenes in each expression.
            batch_extent = extent
            local_imagery = job["source"] in {"sentinel2", "dynamic_world"}
            if local_imagery:
                batch_extent = ee.FeatureCollection([
                    ee.Feature(ee.Geometry(cell["geometry"], proj="EPSG:4326", geodesic=False)) for cell in cells
                ]).geometry(maxError=100).bounds(maxError=100)
            if shared_imagery is None or local_imagery:
                shared_imagery = imagery(ee, job["source"], spec, job["start"], job["end"], batch_extent)
            image, status, count, projection = shared_imagery
            values = reduce_cells(ee, image, spec["units"], cells, projection)
            rows = batch_rows(plan, job, cells, values, status, count)
            write_json(path, {"sha256": digest(rows), "rows": rows})


def finish(run, plan):
    output = run / "environmental-evidence.jsonl"
    temporary = output.with_suffix(".tmp")
    coverage = {}
    statuses = Counter()
    record_count = 0
    with temporary.open("wb") as stream:
        for job in plan["jobs"]:
            available = Counter()
            for path, cells in batch_files(plan, job, run / "batches"):
                for row in checked_batch(path, plan, job, cells):
                    record_count += 1
                    statuses[row["status"]] += 1
                    for variable in row["units"]:
                        if row["statistics"][variable + "_mean"] is not None:
                            available[variable] += 1
                    stream.write(json_bytes(row) + b"\n")
            coverage[job["id"]] = {variable: available[variable] for variable in plan["sources"][job["source"]]["units"]}
    temporary.replace(output)
    manifest = {
        "status": "completed", "recipe": RECIPE, "run_id": plan["plan_sha256"], "code_sha256": plan["code_sha256"],
        "finished_at": now(), "completed_jobs": len(plan["jobs"]), "record_count": record_count,
        "regions": len(plan["regions"]), "coverage_fraction": plan["coverage_fraction"],
        "status_counts": dict(statuses), "available_cells_by_source_period_and_variable": coverage,
        "output_sha256": {output.name: sha(output)},
    }
    write_json(run / "manifest.json", manifest)
    return manifest


def verify_run(run):
    plan, manifest = read_json(run / "plan.json"), read_json(run / "manifest.json")
    verify_plan(plan)
    output = run / "environmental-evidence.jsonl"
    if (manifest["status"] != "completed" or manifest["run_id"] != plan["plan_sha256"]
            or manifest["output_sha256"][output.name] != sha(output)
            or manifest["record_count"] != len(plan["regions"]) * len(plan["jobs"])):
        raise ValueError("Kết quả IR-GEE thiếu bản ghi hoặc không khớp hash")
    return plan, manifest, output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    collect_args = actions.add_parser("collect")
    collect_args.add_argument("--project", required=True)
    collect_args.add_argument("--start", required=True, help="YYYY-MM inclusive")
    collect_args.add_argument("--end", required=True, help="YYYY-MM exclusive")
    collect_args.add_argument("--cell-km", type=int, default=20)
    collect_args.add_argument("--batch-size", type=int, default=24)

    for verb in ("collect", "check", "import"):
        entry = collect_args if verb == "collect" else actions.add_parser(verb)
        entry.add_argument("--run", type=Path, required=True)
        if verb != "check":
            entry.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    query_args = actions.add_parser("query")
    query_args.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    query_args.add_argument("--month", help="YYYY-MM")
    point = query_args.add_mutually_exclusive_group(required=True)
    point.add_argument("--point", nargs=2, type=float, metavar=("LAT", "LON"))
    point.add_argument("--species", help="source_table:species_id")

    args = parser.parse_args()
    try:
        if args.action == "collect":
            with run_lock(args.run):
                plan = plan_for(args)
                if (args.run / "manifest.json").is_file():
                    _, result, _ = verify_run(args.run)
                else:
                    collect(args, plan)
                    result = finish(args.run, plan)
        elif args.action in {"check", "import"}:
            plan, result, path = verify_run(args.run)
            if args.action == "import":
                with path.open("rb") as stream:
                    rows = [json.loads(line) for line in stream]
                if len(rows) != result["record_count"] or not any(row["status"] == "ok" for row in rows):
                    raise ValueError("File kết quả không đủ bản ghi hoặc hoàn toàn thiếu quan sát hợp lệ")
                result = import_run(args.env_file, plan, result, rows)
        else:
            if args.species and (args.species.count(":") != 1 or not all(args.species.split(":"))):
                raise ValueError("Dùng --species source_table:species_id")
            if args.point and not (-90 <= args.point[0] <= 90 and -180 <= args.point[1] <= 180):
                raise ValueError("Dùng --point VI_DO KINH_DO")
            result = lookup(args.env_file, args.point, args.species, parse_month(args.month) if args.month else None)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    except (ValueError, FileNotFoundError) as exc:
        parser.exit(1, f"IR-GEE: {exc}\n")


if __name__ == "__main__":
    main()
