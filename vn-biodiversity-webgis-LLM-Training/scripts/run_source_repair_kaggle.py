"""Paste into one Kaggle cell; input includes the latest native checkpoint."""

from pathlib import Path
from datetime import datetime, timezone
import importlib.util
import hashlib
import json
import os
import subprocess
import sys

BUNDLE_ID = None


def select_bundle(base, expected_manifest_sha256=None, bundle_id=None):
    candidates = []
    for path in base.rglob("source-repair-manifest.json"):
        if not (path.parent / "src/biodiversity_ai/llm/source_repair_training.py").is_file():
            continue
        payload = path.read_bytes()
        manifest = json.loads(payload.decode("utf-8"))
        digest = hashlib.sha256(payload).hexdigest()
        if (manifest.get("repair_policy_version") == "real-source-repair-v3"
                and manifest.get("run_type") == "real_source_repair_v1"
                and (bundle_id is None or manifest.get("bundle_id") == bundle_id)
                and (expected_manifest_sha256 is None or digest == expected_manifest_sha256)):
            candidates.append((path.parent, manifest, digest))
    if not candidates:
        raise ValueError("Không tìm thấy đúng bundle source-repair v3 đã chọn trong Add Input.")
    if len({digest for _, _, digest in candidates}) != 1:
        raise ValueError(f"Có nhiều bundle v3 khác nhau; dùng cell có BUNDLE_ID được đóng gói: {[str(p) for p, _, _ in candidates]}")
    root, manifest, _ = min(candidates, key=lambda item: str(item[0]))
    return root, manifest


def main(expected_manifest_sha256=None):
    import torch
    from IPython.display import FileLink, display

    assert torch.cuda.is_available(), "Anh bật GPU trước khi chạy cell sửa AI04."
    root, manifest = select_bundle(Path("/kaggle/input"), expected_manifest_sha256, BUNDLE_ID)
    if importlib.util.find_spec("tokenizers") is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "tokenizers>=0.20,<1"], check=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    mode = manifest.get("mode", "diagnostic")
    assert mode in ("diagnostic", "train"), f"Unknown mode: {mode}"
    label = "source-diagnostic" if mode == "diagnostic" else "source-repair"
    output = Path("/kaggle/working") / f"STAC_BOT-{label}-{run_id}"
    print("Bundle:", root, flush=True)
    print("Mode:", mode, "\nCheckpoint:", manifest["source"], "\nOutput:", output, flush=True)
    if mode == "diagnostic":
        print("DIAGNOSTIC ONLY — 0 training steps", flush=True)
    environment = dict(os.environ, PYTHONPATH=str(root / "src"), PYTHONUNBUFFERED="1")
    module = "biodiversity_ai.llm.source_diagnostic" if mode == "diagnostic" else "biodiversity_ai.llm.source_repair_training"
    subprocess.run([sys.executable, "-u", "-m", module,
                    "--bundle", str(root), "--output", str(output), "--device", "cuda"],
                   env=environment, check=True)
    display(FileLink(str(output.with_suffix(".zip"))))


if __name__ == "__main__":
    main()
