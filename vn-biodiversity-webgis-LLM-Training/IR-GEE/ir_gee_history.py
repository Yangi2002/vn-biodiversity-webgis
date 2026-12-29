"""Collect a multi-year IR-GEE history or query the monthly time series."""

import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import ir_gee
from gee_storage import RECIPE, read_connection


def months(first, end):
    while first < end:
        yield first
        first = ir_gee.next_month(first)


def windows(first, end, completed):
    start = None
    for month in months(first, end):
        if month in completed:
            if start is not None:
                yield start, month
                start = None
            continue
        if start is not None and month.year != start.year:
            yield start, month
            start = None
        if start is None:
            start = month
    if start is not None:
        yield start, end


def imported_runs(db, first, end, cell_km, project=None):
    return db.execute("""
        SELECT trim(run_id) AS run_id, analysis_start, analysis_end
        FROM public.gee_runs
        WHERE plan->>'recipe'=%s AND plan->>'cell_m'=%s
          AND (%s::text IS NULL OR plan->>'project'=%s) AND analysis_start < %s AND analysis_end > %s
        ORDER BY analysis_start, analysis_end, imported_at
    """, (RECIPE, str(cell_km * 1000), project, project, end, first)).fetchall()


def imported_months(runs):
    return {month for run in runs for month in months(run["analysis_start"], run["analysis_end"])}


def run_name(first, end, revision):
    if first.month == 1 and end == date(first.year + 1, 1, 1):
        name = f"vn-{first.year}"
    else:
        name = f"vn-{first:%Y-%m}_to_{end:%Y-%m}"
    return f"{name}-{revision}" if revision else name


def run_window(args, first, end, folder):
    cli = [sys.executable, "-X", "utf8", str(ir_gee.HERE / "ir_gee.py")]
    common = ["--run", str(folder), "--env-file", str(args.env_file)]
    if not (folder / "manifest.json").is_file():
        if args.revision:
            options = SimpleNamespace(
                start=first.strftime("%Y-%m"), end=end.strftime("%Y-%m"), project=args.project,
                cell_km=args.cell_km, batch_size=24, run=folder, env_file=args.env_file,
            )
            with ir_gee.run_lock(folder):
                plan = ir_gee.plan_for(options)
                if plan.get("revision") not in (None, args.revision):
                    raise ValueError("Thư mục có mã lượt thu lại khác")
                if plan.get("revision") is None:
                    del plan["plan_sha256"]
                    plan["revision"] = args.revision
                    plan["plan_sha256"] = ir_gee.digest(plan)
                    ir_gee.write_json(folder / "plan.json", plan)
                ir_gee.collect(options, plan)
                ir_gee.finish(folder, plan)
        else:
            subprocess.run(cli + [
                "collect", "--project", args.project, "--start", first.strftime("%Y-%m"),
                "--end", end.strftime("%Y-%m"), "--cell-km", str(args.cell_km), *common,
            ], check=True)
    subprocess.run(cli + ["import", *common], check=True)


def sync(args, first, end):
    if first < date(2017, 4, 1) or end > datetime.now(timezone.utc).date().replace(day=1):
        raise ValueError("Chọn kỳ từ 2017-04 đến hết tháng đã kết thúc gần nhất")
    if args.revision and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", args.revision):
        raise ValueError("Mã lượt thu lại chỉ dùng chữ, số, dấu - hoặc _")
    if not args.revision:
        with read_connection(args.env_file) as db:
            completed = imported_months(imported_runs(db, first, end, args.cell_km, args.project))
        for path in sorted(args.run_root.glob("vn-*/plan.json")):
            plan = ir_gee.read_json(path)
            if (plan.get("recipe") != RECIPE or plan.get("project") != args.project
                    or plan.get("cell_m") != args.cell_km * 1000 or plan.get("revision")):
                continue
            begin, stop = map(date.fromisoformat, (plan["analysis_start"], plan["analysis_end_exclusive"]))
            planned = set(months(begin, stop))
            if first <= begin < stop <= end and planned - completed:
                run_window(args, begin, stop, path.parent)
                completed.update(planned)
    else:
        completed = set()
    pending = list(windows(first, end, completed))
    for begin, stop in pending:
        run_window(args, begin, stop, args.run_root / run_name(begin, stop, args.revision))
    print(f"IR-GEE đã đồng bộ kỳ {first:%Y-%m} đến trước {end:%Y-%m}.")


def month_rows(db, run_ids, latitude, longitude, first, end):
    return db.execute("""
        WITH cells AS MATERIALIZED (
            SELECT r.region_key, r.source_region_id
            FROM public.gee_regions r
            WHERE ST_Covers(r.aoi_geom, ST_SetSRID(ST_MakePoint(%s,%s),4326))
        )
        SELECT DISTINCT ON (c.region_key,e.period_start,e.variable,e.source_id)
            trim(c.region_key) AS region_key,c.source_region_id AS cell,
            e.period_start,e.period_end,e.variable,e.value,e.unit,e.availability,e.missing_reason,
            e.source_id,e.catalog_url,e.scale_m,trim(e.run_id) AS run_id,e.evidence_id
        FROM public.gee_environmental_values e JOIN cells c USING(region_key)
        JOIN public.gee_runs r USING(run_id)
        WHERE e.run_id=ANY(%s) AND NOT e.static_reference AND e.period_start >= %s AND e.period_end <= %s
        ORDER BY c.region_key,e.period_start,e.variable,e.source_id,
            (e.value IS NULL),r.finished_at DESC,r.imported_at DESC,e.evidence_id
    """, (longitude, latitude, run_ids, first, end)).fetchall()


def history(args, first, end):
    with read_connection(args.env_file) as db:
        db.execute("SET LOCAL statement_timeout = '60s'")
        runs = imported_runs(db, first, end, args.cell_km)
        if args.species:
            table, species = args.species.split(":", 1)
            points = db.execute("""
                SELECT o.latitude,o.longitude,array_agg(DISTINCT o.gbif_occurrence_key) AS gbif_keys
                FROM public.species_gbif_occurrence_matches m
                JOIN public.gbif_occurrences o USING(gbif_occurrence_key)
                WHERE m.source_table=%s AND m.species_id=%s
                  AND upper(o.source_payload::jsonb->>'countryCode')='VN'
                  AND NOT coalesce(o.has_geospatial_issue,false)
                  AND o.longitude BETWEEN -180 AND 180 AND o.latitude BETWEEN -90 AND 90
                GROUP BY 1,2 ORDER BY 1,2
            """, (table, species)).fetchall()
        else:
            points = [{"latitude": args.point[0], "longitude": args.point[1]}]
        run_ids = [row["run_id"] for row in runs]
        for point in points:
            point["monthly"] = month_rows(db, run_ids, point["latitude"], point["longitude"], first, end) if runs else []
    completed = imported_months(runs)
    return {
        "start": first, "end_exclusive": end, "runs": runs,
        "months_not_imported": [m.strftime("%Y-%m") for m in months(first, end) if m not in completed],
        "points": points,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    collect_args = actions.add_parser("sync", help="Collect and import missing calendar periods")
    collect_args.add_argument("--project", required=True)
    collect_args.add_argument("--run-root", type=Path, default=ir_gee.HERE / "runs")
    collect_args.add_argument("--revision", help="New revision label to fetch an already imported period again")
    query_args = actions.add_parser("history", help="Query a monthly series from imported runs")
    location = query_args.add_mutually_exclusive_group(required=True)
    location.add_argument("--point", nargs=2, type=float, metavar=("LAT", "LON"))
    location.add_argument("--species", help="source_table:species_id")

    for action in (collect_args, query_args):
        action.add_argument("--start", default="2017-04")
        action.add_argument("--end", default=datetime.now(timezone.utc).strftime("%Y-%m"), help="YYYY-MM exclusive")
        action.add_argument("--cell-km", type=int, default=20)
        action.add_argument("--env-file", type=Path, default=ir_gee.DEFAULT_ENV)
    args = parser.parse_args()
    try:
        first, end = ir_gee.parse_month(args.start), ir_gee.parse_month(args.end)
        if first >= end or not 10 <= args.cell_km <= 50:
            raise ValueError("Kỳ kết thúc phải sau kỳ bắt đầu; --cell-km từ 10 đến 50")
        if args.action == "sync":
            sync(args, first, end)
        else:
            if args.point and not (-90 <= args.point[0] <= 90 and -180 <= args.point[1] <= 180):
                raise ValueError("Dùng --point VI_DO KINH_DO")
            if args.species and (args.species.count(":") != 1 or not all(args.species.split(":"))):
                raise ValueError("Dùng --species source_table:species_id")
            print(json.dumps(history(args, first, end), ensure_ascii=False, indent=2, default=str))
    except subprocess.CalledProcessError as exc:
        parser.exit(exc.returncode, "IR-GEE dừng ở lượt gặp lỗi. Chạy lại để tiếp tục.\n")
    except (ValueError, FileNotFoundError) as exc:
        parser.exit(1, f"IR-GEE: {exc}\n")


if __name__ == "__main__":
    main()
