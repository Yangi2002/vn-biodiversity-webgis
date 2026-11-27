"""Paste this file into ONE existing Kaggle cell after attaching the AI05 bundle."""

from pathlib import Path
from datetime import datetime, timezone
import importlib.util
import os
import subprocess
import sys


def main():
    import torch
    from IPython.display import FileLink, display

    assert torch.cuda.is_available(), "Anh bật GPU cho cell đánh giá này."
    roots = [path.parent for path in Path("/kaggle/input").rglob("ai05-manifest.json")
             if (path.parent / "src/biodiversity_ai/llm/ai05_evaluation.py").is_file()]
    assert len(roots) == 1, f"Cần đúng một dataset AI05: {roots}"
    root = roots[0]
    if importlib.util.find_spec("tokenizers") is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "tokenizers>=0.20,<1"], check=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = Path("/kaggle/working") / f"STAC_BOT-AI05-{run_id}"
    environment = dict(os.environ, PYTHONPATH=str(root / "src"), PYTHONUNBUFFERED="1")
    print("AI05 chỉ đánh giá:", root, "\nOutput:", output, flush=True)
    subprocess.run([sys.executable, "-u", "-m", "biodiversity_ai.llm.ai05_evaluation",
                    "--bundle", str(root), "--output", str(output), "--device", "cuda"],
                   env=environment, check=True)
    print("Tải metrics và predictions:")
    display(FileLink(str(output.with_suffix(".zip"))))


if __name__ == "__main__":
    main()
