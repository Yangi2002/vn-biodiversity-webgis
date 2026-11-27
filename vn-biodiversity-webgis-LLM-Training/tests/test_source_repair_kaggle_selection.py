import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


def selector():
    path = Path(__file__).resolve().parents[1] / "scripts/run_source_repair_kaggle.py"
    spec = importlib.util.spec_from_file_location("repair_kaggle_selection", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.select_bundle


def bundle(base, name, version="real-source-repair-v3"):
    root = base / name
    code = root / "src/biodiversity_ai/llm/source_repair_training.py"
    code.parent.mkdir(parents=True)
    code.write_text("# fixture", encoding="utf-8")
    payload = json.dumps({"run_type": "real_source_repair_v1", "repair_policy_version": version, "bundle_id": name,
                          "fixture_id": name}).encode()
    (root / "source-repair-manifest.json").write_bytes(payload)
    return root, hashlib.sha256(payload).hexdigest()


def test_old_bundle_does_not_make_v3_selection_ambiguous(tmp_path):
    bundle(tmp_path, "old", "real-source-repair-v1")
    current, digest = bundle(tmp_path, "current")
    assert selector()(tmp_path)[0] == current
    assert selector()(tmp_path, digest)[0] == current


def test_distinct_v3_inputs_require_an_explicit_identity(tmp_path):
    bundle(tmp_path, "first")
    current, digest = bundle(tmp_path, "current")
    with pytest.raises(ValueError, match="nhiều bundle"):
        selector()(tmp_path)
    assert selector()(tmp_path, digest)[0] == current
    assert selector()(tmp_path, bundle_id="current")[0] == current
    with pytest.raises(ValueError, match="Không tìm thấy"):
        selector()(tmp_path, "wrong-hash")
