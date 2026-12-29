"""Offline recovery tests; no EE authentication, network or database access."""

from copy import deepcopy

import pytest
import repair_gee as repair


def example():
    parent = {"evidence_id": "abc", "region_id": "gbif-123", "source": "era5_land",
              "start": "2024-01-01", "end_exclusive": "2024-02-01",
              "status": "no_valid_pixels", "statistics": {"reference_count": 0},
              "units": {k: "unit" for k in repair.BANDS}}
    region = {"region_id": "gbif-123", "geometry": {"type": "Point",
                                                   "coordinates": [105.95, 10.25]}}
    props = {k: 0 for k in repair.BANDS}
    props.update({"valid_" + k: 1 for k in repair.BANDS})
    props.update({"air_temperature_c": 28, "soil_temperature_0_7cm_c": 29,
                  "soil_water_0_7cm": 0.3})
    return parent, region, {"properties": props, "geometry": region["geometry"]}


def test_masked_placeholder_never_becomes_real_zero():
    p, r, feature = example()
    feature["properties"]["valid_precipitation_mm"] = 0
    result = repair.decode_sample(p, feature, r, {})
    assert result["values"]["precipitation_mm"] is None
    assert result["status"] == "partial"
    assert result["sample_point"] == r["geometry"]


def test_real_zero_rain_preserved():
    p, r, feature = example()
    result = repair.decode_sample(p, feature, r, {})
    assert result["values"]["precipitation_mm"] == 0
    assert result["status"] == "recovered"
    assert "not 500m AOI mean" in result["spatial_support"]


def test_all_masked_stays_missing():
    p, r, feature = example()
    for k in repair.BANDS:
        feature["properties"]["valid_" + k] = 0
    result = repair.decode_sample(p, feature, r, {})
    assert all(v is None for v in result["values"].values())
    assert result["status"] == "still_missing"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -10, 10001])
def test_bad_recovered_rain_rejected(bad):
    p, r, feature = example()
    feature["properties"]["precipitation_mm"] = bad
    with pytest.raises(ValueError, match="Invalid recovered"):
        repair.decode_sample(p, feature, r, {})


@pytest.mark.parametrize("mutation", [None, "foreign_point", "duplicate", "wrong_units"])
def test_payload_validation_rejects_changed_provenance(mutation):
    p, r, f = example()
    bundle = {"rows": [p], "run_id": "run", "plan": {"regions": [r]}}
    record = repair.decode_sample(p, f, r, {})
    payload = {"schema_version": "stac-gee-era5-recovery-v1",
               "request": {"base_run_id": "run", "method": repair.METHOD}, "records": [record]}
    if mutation == "foreign_point":
        record["sample_point"] = {"type": "Point", "coordinates": [16, 17]}
    elif mutation == "duplicate":
        payload["records"].append(deepcopy(record))
    elif mutation == "wrong_units":
        record["units"]["precipitation_mm"] = "metres"
    payload["payload_sha256"] = repair.digest(payload)
    if mutation:
        with pytest.raises(ValueError):
            repair.validate_recovery(bundle, payload)
    else:
        assert repair.validate_recovery(bundle, payload) == [record]


def test_targets_do_not_recover_cloud_gaps_or_overwrite_valid_era5():
    p, _, _ = example()
    rows = [p, {**p, "source": "modis_lst"}, {**p, "status": "ok"},
            {**p, "source": "dynamic_world", "status": "no_images"},
            {**p, "statistics": {"reference_count": 1}}]
    assert repair.targets({"rows": rows}) == [p]


def test_fetch_resume_uses_checkpoints_without_ee(tmp_path, monkeypatch):
    from biodiversity_ai.geoai.gee import engine

    p, r, f = example()
    bundle = {"rows": [p], "run_id": "run", "plan": {"regions": [r]}}
    calls = []
    monkeypatch.setattr(engine, "EarthEngineClient", lambda project: object())

    def sample(client, plan, rows):
        calls.append(1)
        return [repair.decode_sample(p, f, r, {})]

    monkeypatch.setattr(repair, "sample_month", sample)
    output = tmp_path / "recovery"
    result = repair.fetch(bundle, output, "offline-test")
    assert result["records"] == 1
    payload = repair.read_json(output / "recoveries.json")
    repair.validate_recovery(bundle, payload)
    assert not (output / ".fetch.lock").exists()
    monkeypatch.setattr(engine, "EarthEngineClient", lambda project: pytest.fail("Unneeded EE call"))
    repair.fetch(bundle, output, "offline-test", resume=True)
    assert calls == [1]
    assert repair.read_json(output / "recoveries.json") == payload
    with pytest.raises(ValueError, match="Output exists"):
        repair.fetch(bundle, output, "offline-test")


def test_fetch_failure_retains_request_for_resume(tmp_path, monkeypatch):
    from biodiversity_ai.geoai.gee import engine

    p, r, _ = example()
    bundle = {"rows": [p], "run_id": "run", "plan": {"regions": [r]}}
    monkeypatch.setattr(engine, "EarthEngineClient", lambda project: object())

    def fail(*args):
        raise RuntimeError("Simulated remote failure")

    monkeypatch.setattr(repair, "sample_month", fail)
    output = tmp_path / "recovery"
    with pytest.raises(RuntimeError):
        repair.fetch(bundle, output, "offline-test")
    assert (output / "request.json").exists()
    assert not (output / ".fetch.lock").exists()
    assert not (output / "recoveries.json").exists()


@pytest.mark.parametrize("copy_fails", [False, True])
def test_consolidation_drops_only_after_every_copy_verified(monkeypatch, copy_fails):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    queries, wrappers = [], []
    payload = {"values": {"precipitation_mm": 0}, "country_code": "VN"}

    class Connection:
        def execute(self, query):
            queries.append(query)
            if "to_regclass" in query:
                return SimpleNamespace(fetchone=lambda: ("gee_era5_recoveries",))
            if query.startswith("SELECT recovery_id"):
                return SimpleNamespace(fetchall=lambda: [(
                    "id", "run", "parent", repair.METHOD, "recovered",
                    datetime(2026, 12, 8, tzinfo=UTC), payload)])
            return None

    def store(conn, wrapper):
        wrappers.append(wrapper)
        repair.require(not copy_fails, "Copy verification failed")

    monkeypatch.setattr(repair, "store_supplement", store)
    if copy_fails:
        with pytest.raises(ValueError, match="Copy verification"):
            repair.consolidate_legacy(Connection())
        assert not any(q.startswith("DROP TABLE") for q in queries)
    else:
        assert repair.consolidate_legacy(Connection()) == 1
        assert queries[-1] == "DROP TABLE public.gee_era5_recoveries"
        assert wrappers[0]["payload"] == payload
        assert wrappers[0]["evidence_id"] == "parent"
