"""Run in a Kaggle code cell after attaching the STAC_BOT training bundle."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import torch

assert torch.cuda.is_available(), "Enable Kaggle GPU before running this cell."
roots = [path.parent for path in Path("/kaggle/input").rglob("pyproject.toml")
         if (path.parent / "src/biodiversity_ai/llm/pretrain.py").is_file()
         and ((path.parent / "artifacts/pretraining/corpus-v3/audit-report.json").is_file()
              or (path.parent / "corpus-v3/audit-report.json").is_file())]
assert len(roots) == 1, f"Attach exactly one current training bundle: {roots}"
root = roots[0]
data_root = (root / "artifacts/pretraining"
             if (root / "artifacts/pretraining/corpus-v3").is_dir() else root)
corpus = data_root / "corpus-v3"
tokenizer = data_root / "tokenizer-v1"
assert (tokenizer / "tokenizer.json").is_file(), tokenizer
assert (root / "configs/transformer.json").is_file(), root
print("Project:", root, "\nCorpus:", corpus, "\nTokenizer:", tokenizer, flush=True)
output = Path("/kaggle/working/STAC_BOT-pretraining-pilot-v1")
assert not output.exists(), "Output already exists; preserve checkpoints before a new run."
approval = Path("/kaggle/working/STAC_BOT-pilot-approval.json")
approval.write_text(json.dumps({
    "approved_for_training": True,
    "report_sha256": hashlib.sha256((corpus / "audit-report.json").read_bytes()).hexdigest(),
    "reviewer": "Dataset owner: explicit request to begin training, 2026-11-16",
    "quality_review_notes": "Approved for a research pilot after automated QA. Scientific claims have not all been manually verified; not a production release.",
}, indent=2), encoding="utf-8")

import os

environment = os.environ.copy()
environment["PYTHONPATH"] = str(root / "src")
subprocess.run([
    sys.executable, "-u", "-m", "biodiversity_ai.llm.pretrain",
    "--corpus-directory", str(corpus),
    "--approval", str(approval),
    "--tokenizer-directory", str(tokenizer),
    "--config", str(root / "configs/transformer.json"),
    "--output-directory", str(output),
    "--device", "cuda", "--max-steps", "100", "--batch-size", "4",
    "--evaluate-every", "25", "--save-every", "50",
], env=environment, check=True)
print("Saved checkpoints and metrics:", output)
