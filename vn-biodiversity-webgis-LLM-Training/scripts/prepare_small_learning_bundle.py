"""Package ONE self-contained Kaggle input, including the preserved repair checkpoint."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.evidence_reading import reading_cases, score_reading_answer
from biodiversity_ai.llm.instruction_data import encode_example
from biodiversity_ai.llm.small_learning_data import training_cases, validate_split
from biodiversity_ai.llm.training_data import file_hash

KAGGLE_CELL = '''from pathlib import Path
from datetime import datetime, timezone
import importlib.util, os, subprocess, sys
import torch
from IPython.display import FileLink, display

assert torch.cuda.is_available(), "Bật GPU trước khi chạy cell này."
roots = [p.parent for p in Path('/kaggle/input').rglob('small-learning-manifest.json')
         if (p.parent / 'src/biodiversity_ai/llm/small_learning.py').is_file()]
assert len(roots) == 1, f'Cần đúng một dataset small-learning mới: {roots}'
root = roots[0]
if importlib.util.find_spec('tokenizers') is None:
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'tokenizers>=0.20,<1'], check=True)
run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
output = Path('/kaggle/working') / f'STAC_BOT-small-learning-{run_id}'
print('Input:', root, '\\nOutput:', output, flush=True)
environment = dict(os.environ, PYTHONPATH=str(root / 'src'), PYTHONUNBUFFERED='1')
subprocess.run([sys.executable, '-u', '-m', 'biodiversity_ai.llm.small_learning',
                '--bundle', str(root), '--output', str(output), '--device', 'cuda', '--execute'],
               env=environment, check=True)
display(FileLink(str(output.with_suffix('.zip'))))
'''


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def review_source(archive_path):
    with ZipFile(archive_path) as archive:
        summary = json.loads(archive.read("round-summary.json"))
        checksums = json.loads(archive.read("checksums.json"))
        if summary.get("run_type") != "research_repair_v2":
            raise ValueError("Select the preserved REPAIR result ZIP, not a training-input bundle")
        for name in ("sft/best.pt", "transformer.json", "tokenizer.json"):
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != checksums.get(name):
                raise ValueError(f"Original archive hash mismatch: {name}")
            if name == "sft/best.pt" and digest.hexdigest() != summary["candidate_sha256"]:
                raise ValueError("Original selected checkpoint hash mismatch")
        config = json.loads(archive.read("transformer.json"))
        original_sft = json.loads(archive.read("sft/manifest.json"))
        if (original_sft["config_sha256"] != checksums["transformer.json"]
                or original_sft["tokenizer_sha256"] != checksums["tokenizer.json"]):
            raise ValueError("Original checkpoint/config/tokenizer lineage mismatch")
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_str(archive.read("tokenizer.json").decode("utf-8"))
    train, development = training_cases(), reading_cases()
    split = validate_split(train, development)
    lengths = []
    for row in train:
        encoded = encode_example(row, tokenizer, config["generator"]["context_length"])
        if encoded is None:
            raise ValueError(f"Probe exceeds context: {row['example_id']}")
        lengths.append(len(encoded["input_ids"]))
        if not score_reading_answer(row, row["expected_answer"])["task_pass"]:
            raise ValueError(f"Invalid authored training target: {row['example_id']}")
    return {"source_checkpoint_sha256": summary["candidate_sha256"],
            "source_archive_filename": archive_path.name, "split": split,
            "maximum_train_context_tokens": max(lengths),
            "original_checkpoint_preserved": True, "self_contained_checkpoint": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--research-archive", type=Path, required=True)
    parser.add_argument("--max-steps", type=int, default=400)
    parser.add_argument("--evaluate-every", type=int, default=50)
    parser.add_argument("--review-only", action="store_true")
    args = parser.parse_args()
    if min(args.max_steps, args.evaluate_every) < 1:
        parser.error("Step budgets must be positive")
    root = args.project_root.resolve()
    review = review_source(args.research_archive)
    print(json.dumps(review, ensure_ascii=False, indent=2))
    if args.review_only:
        return
    name = "stac-bot-small-learning-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = root / "artifacts/kaggle" / name
    if output.exists() or output.with_suffix(".zip").exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (output / "checkpoint").mkdir()
    (output / "probe").mkdir()
    with ZipFile(args.research_archive) as archive:
        for source, target in [("sft/best.pt", "checkpoint/source.pt"),
                               ("transformer.json", "transformer.json"), ("tokenizer.json", "tokenizer.json")]:
            with archive.open(source) as source_stream, (output / target).open("wb") as destination:
                shutil.copyfileobj(source_stream, destination)
    # Catch any source-file change between the read-only review and copy.
    if file_hash(output / "checkpoint/source.pt") != review["source_checkpoint_sha256"]:
        raise ValueError("Source checkpoint changed while packaging")
    write_rows(output / "probe/train.jsonl", training_cases())
    write_rows(output / "probe/development.jsonl", reading_cases())
    (output / "RUN_KAGGLE_CELL.py").write_text(KAGGLE_CELL, encoding="utf-8")
    manifest = {"run_type": "small_learning_diagnostic_v1", "diagnostic_only": True,
                "seed": 3407, **review,
                "budget": {"max_steps": args.max_steps, "evaluate_every": args.evaluate_every,
                           "batch_size": 4, "learning_rate": 0.0003, "max_new_tokens": 64},
                "selection_uses": "train_only", "dropout_disabled": True, "weight_decay": 0.0,
                "files_sha256": {p.relative_to(output).as_posix(): file_hash(p)
                                 for p in output.rglob("*") if p.is_file()}}
    write_json(output / "small-learning-manifest.json", manifest)
    with ZipFile(output.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(f"ONE INPUT ZIP: {output.with_suffix('.zip')}")
    print(f"REPLACE THE CURRENT KAGGLE CELL WITH: {output / 'RUN_KAGGLE_CELL.py'}")
    print("Source checkpoint IS INCLUDED. No second dataset is required. No model was trained locally.")


if __name__ == "__main__":
    main()
