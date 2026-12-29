import json
import os
from pathlib import Path

import pytest

import collect_ba_benh as collector
from import_gee import BundleValidationError


def plan():
    return {"kind": collector.KIND, "country_code": "VN", "species_id": collector.SPECIES,
            "project": "test-project", "collector_sha256": "a" * 64,
            "analysis_start": "2024-11-01", "analysis_end_exclusive": "2024-12-01",
            "sources": collector.SOURCES,
            "vietnam_boundary": {"geometry_sha256": collector.VN_BOUNDARY},
            "regions": [{"anchor": 1, "region_id": "mock-region", "area_m2": 50,
                         "geometry": {"type": "Point", "coordinates": [106.0, 11.0]},
                         "aoi_geometry": {"type": "MultiPolygon", "coordinates": [[[
                             [106.0, 11.0], [106.1, 11.0], [106.1, 11.1], [106.0, 11.0]
                         ]]]}}]}


def test_resume_preserves_finished_batches_and_rejects_tampering(tmp_path):
    run = tmp_path / "run"
    calls = []

    def failed_sampler(engine, request, source):
        calls.append(source)
        if source == collector.HUMIDITY:
            raise TimeoutError
        return lambda regions: [(0.0, 0.9, "ok", 10)]

    with pytest.raises(TimeoutError):
        collector.collect(run, plan(), False, lambda project: None, failed_sampler)
    assert not (run / ".collect.lock").exists()
    assert not (run / "manifest.json").exists()

    def resume_sampler(engine, request, source):
        calls.append(source)
        return lambda regions: [(80.0, None, "ok", 720)]

    collector.collect(run, plan(), True, lambda project: None, resume_sampler)
    assert calls == [collector.NDVI, collector.HUMIDITY, collector.HUMIDITY]
    bundle = collector.checked_bundle(run)
    assert bundle["anchors"] == {"mock-region": 1}
    assert bundle["rows"][0]["statistics"] == {"ndvi_mean": 0.0}
    assert bundle["rows"][1]["statistics"] == {"relative_humidity_pct_mean": 80.0}
    ndvi = run / "sentinel2-01.json"
    payload = json.loads(ndvi.read_bytes())
    payload["samples"][0][0] = .5
    ndvi.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(BundleValidationError, match="changed"):
        collector.checked_bundle(run)


@pytest.mark.parametrize("sample", [(101.0, None, "ok", 720), (80.0, None, "ok", 719)])
def test_relative_humidity_requires_physical_range_and_complete_hours(sample):
    with pytest.raises(BundleValidationError):
        collector.validate_sample(collector.HUMIDITY, sample, plan())
    collector.validate_sample(collector.HUMIDITY, (None, None, "incomplete_month", 719), plan())


@pytest.mark.parametrize("source,image_count", [(collector.NDVI, 50), (collector.HUMIDITY, 720)])
def test_earth_engine_expression_serializes_without_network(source, image_count, monkeypatch):
    ee = pytest.importorskip("ee")
    from ee import _cloud_api_utils, apitestcase

    client = apitestcase.ApiTestCase()
    fixture = Path(os.environ.get("STAC_TEST_EE_ALGORITHMS", str(
        Path(apitestcase.__file__).parent / "tests" / "algorithms.json"
    )))
    if not fixture.is_file():
        pytest.skip("Earth Engine wheel lacks the offline algorithm signatures")

    algorithms = _cloud_api_utils.convert_algorithms(json.loads(fixture.read_text(encoding="utf-8")))
    with monkeypatch.context() as patch:
        patch.setattr(apitestcase, "GetAlgorithms", lambda: algorithms)
        client.setUp()
        try:
            support = .9 if source == collector.NDVI else 720
            value = .5 if source == collector.NDVI else 80
            requests = iter([image_count, {"features": [{"properties": {"row": 0, "value": value, "support": support}}]}])

            def compute(obj):
                obj.serialize()
                return next(requests)

            patch.setattr(ee.data, "computeValue", compute)
            request = plan()
            sample = collector.source_sampler(ee, request, source)(request["regions"])
            assert sample[0][0] == value and sample[0][2] == "ok"
        finally:
            client.tearDown()
