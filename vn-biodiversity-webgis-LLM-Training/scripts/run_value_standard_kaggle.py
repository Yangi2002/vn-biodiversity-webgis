"""One existing Kaggle cell; the bundle already contains the pinned baseline."""

from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

BUNDLE_ID = None


def main():
    import torch
    from IPython.display import FileLink, display
    assert torch.cuda.is_available(), "Anh bật GPU trước khi chạy."
    roots = []
    for path in Path("/kaggle/input").rglob("value-standard-manifest.json"):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("version") == "value-standard-tune-v4" and manifest.get("bundle_id") == BUNDLE_ID:
            roots.append(path.parent)
    assert len(roots) == 1, f"Cần đúng dataset của cell này: {BUNDLE_ID}; tìm thấy {roots}"
    root = roots[0]
    if importlib.util.find_spec("tokenizers") is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "tokenizers>=0.20,<1"], check=True)
    output = Path("/kaggle/working") / ("STAC_BOT-value-standard-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    environment = dict(os.environ, PYTHONPATH=str(root / "src"), PYTHONUNBUFFERED="1")
    print("Pinned value-SFT standard; one bounded attempt. Output:", output, flush=True)
    subprocess.run([sys.executable, "-u", "-m", "biodiversity_ai.llm.value_standard_tuning",
                    "--bundle", str(root), "--output", str(output), "--device", "cuda"], env=environment, check=True)
    display(FileLink(str(output.with_suffix(".zip"))))


if __name__ == "__main__":
    main()
