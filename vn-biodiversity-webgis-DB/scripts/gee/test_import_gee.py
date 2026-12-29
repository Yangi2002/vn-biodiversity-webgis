"""Offline import safeguards; no database, network or model execution."""

import importlib.util
import json
from pathlib import Path

import pytest

from biodiversity_ai.geoai.gee.collect import collect
from biodiversity_ai.geoai.gee.plan import build_plan, digest

SPEC = importlib.util.spec_from_file_location("import_gee", Path(__file__).with_name("import_gee.py"))
importer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(importer)


@pytest.fixture
def bundle_files(tmp_path):
    regions = tmp_path / "regions.geojson"
    regions.write_text(json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature", "properties": {"region_id": "gbif-123", "gbif_occurrence_key": "123"},
        "geometry": {"type": "Point", "coordinates": [105.95, 10.25]},
    }]}), encoding="utf-8")
    plan = build_plan(regions, "2024-01-01", "2024-02-01", "chirps")

    class Client:
        def collect_job(self, plan, job):
            return {"status": "ok", "metadata": {"scene_count": 6, "image_ids": []},
                    "features": [{"properties": {"region_id": "gbif-123",
                        "vietnam_area_m2": 776000, "reference_count": 1,
                        "observed_precipitation_mm_count": 1,
                        "observed_precipitation_mm_mean": 0,
                        "observed_precipitation_mm_min": None}}]}

    run = tmp_path / "run"
    collect(plan, run, lambda project: Client(), project="offline-test")
    return run, regions


def test_complete_bundle_preserves_zero_null_and_anchor(bundle_files):
    data = importer.load_bundle(*bundle_files)
    assert data["anchors"] == {"gbif-123": 123}
    assert data["rows"][0]["statistics"]["observed_precipitation_mm_mean"] == 0
    assert data["rows"][0]["statistics"]["observed_precipitation_mm_min"] is None
    assert importer.load_bundle(*bundle_files)["run_id"] == data["run_id"]


def test_dry_run_never_connects(bundle_files, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("Dry run accessed database configuration")
    monkeypatch.setattr(importer, "local_dsn", forbidden)
    run, regions = bundle_files
    assert importer.main(["--run", str(run), "--regions", str(regions)]) == 0
    assert json.loads(capsys.readouterr().out)["database_accessed"] is False


@pytest.mark.parametrize("mutation", ["output", "checkpoint", "incomplete", "lock", "regions"])
def test_reject_incomplete_or_modified_input(bundle_files, mutation):
    run, regions = bundle_files
    if mutation == "output":
        with (run / "environmental-evidence.jsonl").open("a") as stream:
            stream.write("{}\n")
    elif mutation == "checkpoint":
        p = run / "chirps-2024-01-01.json"
        d = importer.read_json(p)
        d["records"][0]["country_code"] = "TH"
        p.write_text(json.dumps(d), encoding="utf-8")
    elif mutation == "incomplete":
        p = run / "manifest.json"
        d = importer.read_json(p)
        d["status"] = "running"
        p.write_text(json.dumps(d), encoding="utf-8")
    elif mutation == "lock":
        (run / ".collect.lock").touch()
    else:
        regions.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        importer.load_bundle(run, regions)


def test_region_key_distinguishes_buffer_and_boundary():
    r = {"region_id": "gbif-123", "geometry": {"type": "Point", "coordinates": [106, 10]},
         "buffer_m": 500}
    assert importer.region_key(r, "a") != importer.region_key({**r, "buffer_m": 1000}, "a")
    assert importer.region_key(r, "a") != importer.region_key(r, "b")
    assert importer.region_key(r, "a") == digest({"region": r, "boundary_sha256": "a"})


@pytest.mark.parametrize("host", ["db.example.com", "localhost,db.example.com"])
def test_reject_remote_db(host, monkeypatch):
    monkeypatch.setenv("BIODIVERSITY_DATABASE_URL", f"postgresql://test:test@{host}/test")
    monkeypatch.delenv("BIODIVERSITY_DATABASE_SCHEMA", raising=False)
    with pytest.raises(ValueError, match="localhost"):
        importer.local_dsn(None)


def test_reject_remote_address_override(monkeypatch):
    monkeypatch.setenv("BIODIVERSITY_DATABASE_URL", "postgresql://test:test@localhost/test")
    monkeypatch.setenv("PGHOSTADDR", "203.0.113.10")
    monkeypatch.delenv("BIODIVERSITY_DATABASE_SCHEMA", raising=False)
    with pytest.raises(ValueError, match="PGHOSTADDR"):
        importer.local_dsn(None)


def test_missing_env_names_path_without_accessing_db(bundle_files, tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("Missing .env must fail before any database connection")
    monkeypatch.setattr(importer, "import_bundle", forbidden)
    run, regions = bundle_files
    missing = tmp_path / "missing.env"
    assert importer.main(["--run", str(run), "--regions", str(regions),
                          "--env-file", str(missing), "--execute"]) == 1
    output = capsys.readouterr().err
    assert "Environment file not found" in output
    assert str(missing.resolve()) in output


def test_missing_run_names_file(tmp_path, capsys):
    run = tmp_path / "missing-run"
    assert importer.main(["--run", str(run), "--regions", str(tmp_path / "regions.json"),
                          "--execute"]) == 1
    assert str((run / "plan.json").resolve()) in capsys.readouterr().err
