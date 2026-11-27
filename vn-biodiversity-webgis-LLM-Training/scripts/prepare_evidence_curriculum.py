"""Prepare one curriculum dataset with its existing research checkpoint. Never trains."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.evidence_curriculum_data import make_partition, validate_partitions
from biodiversity_ai.llm.evidence_reading import reading_cases
from biodiversity_ai.llm.instruction_data import encode_example
from biodiversity_ai.llm.training_data import file_hash
from prepare_small_learning_bundle import review_source as review_repair_archive

KAGGLE_CELL = '''from pathlib import Path
from datetime import datetime, timezone
import importlib.util
import json
import os
import subprocess
import sys

def main():
    import torch
    from IPython.display import FileLink, display
    assert torch.cuda.is_available(), "Bật GPU trước khi chạy riêng cell này."
    roots = [p.parent for p in Path('/kaggle/input').rglob('evidence-curriculum-manifest.json')
             if (p.parent / 'src/biodiversity_ai/llm/evidence_curriculum.py').is_file()]
    assert len(roots) == 1, f'Cần đúng một dataset evidence-curriculum mới: {roots}'
    root = roots[0]
    if importlib.util.find_spec('tokenizers') is None:
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'tokenizers>=0.20,<1'], check=True)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output = Path('/kaggle/working') / f'STAC_BOT-evidence-curriculum-{run_id}'
    manifest = json.loads((root / 'evidence-curriculum-manifest.json').read_text(encoding='utf-8'))
    print('Input:', root, '\\nOutput:', output, flush=True)
    print('Budget:', manifest['budget'], flush=True)
    environment = dict(os.environ, PYTHONPATH=str(root / 'src'), PYTHONUNBUFFERED='1')
    subprocess.run([sys.executable, '-u', '-m', 'biodiversity_ai.llm.evidence_curriculum',
                    '--bundle', str(root), '--output', str(output), '--device', 'cuda', '--execute'],
                   env=environment, check=True)
    display(FileLink(str(output.with_suffix('.zip'))))

if __name__ == '__main__':
    main()
'''


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def review(root, source_archive, sizes):
    source = review_repair_archive(source_archive)
    data = {part: make_partition(part, count) for part, count in sizes.items()}
    audit = validate_partitions(data)
    from tokenizers import Tokenizer
    with ZipFile(source_archive) as archive:
        tokenizer = Tokenizer.from_str(archive.read("tokenizer.json").decode("utf-8"))
        config = json.loads(archive.read("transformer.json"))
    context = config["generator"]["context_length"]
    max_lengths = {}
    for part, rows in data.items():
        lengths = []
        for row in rows:
            encoded = encode_example(row, tokenizer, context)
            if encoded is None:
                raise ValueError(f"Row exceeds context; nothing packaged: {row['example_id']}")
            lengths.append(len(encoded["input_ids"]))
        max_lengths[part] = max(lengths)
    report = {"source_checkpoint_sha256": source["source_checkpoint_sha256"],
              "source_archive_filename": source_archive.name, "data_audit": audit,
              "maximum_context_tokens": max_lengths, "context_limit": context,
              "source_checkpoint_included": True, "images_and_real_sources_included": False,
              "assessment_used_for_training_or_selection": False, "training_executed": False}
    return report, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--research-archive", type=Path, required=True)
    parser.add_argument("--train-groups", type=int, default=128)
    parser.add_argument("--development-groups", type=int, default=24)
    parser.add_argument("--assessment-groups", type=int, default=24)
    parser.add_argument("--max-steps", type=int, default=1200)
    parser.add_argument("--review-only", action="store_true")
    args = parser.parse_args()
    if min(args.train_groups, args.development_groups, args.assessment_groups) < 2 or args.max_steps < 1:
        parser.error("At least two groups per partition and positive steps are required")
    root = args.project_root.resolve()
    report, data = review(root, args.research_archive,
                          {"train": args.train_groups, "validation": args.development_groups, "assessment": args.assessment_groups})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.review_only:
        return
    name = "stac-bot-evidence-curriculum-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = root / "artifacts/kaggle" / name
    if output.exists() or output.with_suffix(".zip").exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (output / "checkpoint").mkdir()
    (output / "curriculum").mkdir()
    with ZipFile(args.research_archive) as archive:
        for source, target in [("sft/best.pt", "checkpoint/source.pt"),
                               ("transformer.json", "transformer.json"), ("tokenizer.json", "tokenizer.json")]:
            with archive.open(source) as original, (output / target).open("wb") as destination:
                shutil.copyfileobj(original, destination)
    if file_hash(output / "checkpoint/source.pt") != report["source_checkpoint_sha256"]:
        raise ValueError("Checkpoint changed between review and packaging")
    for part, rows in data.items():
        write_rows(output / f"curriculum/{part}.jsonl", rows)
    write_rows(output / "curriculum/exposed-regression.jsonl", reading_cases())
    (output / "RUN_KAGGLE_CELL.py").write_text(KAGGLE_CELL, encoding="utf-8")
    manifest = {"run_type": "evidence_curriculum_sft_v1", "seed": 3407, **report,
                "budget": {"max_steps": args.max_steps, "evaluate_every": 200, "batch_size": 8,
                           "learning_rate": 0.0001, "max_new_tokens": 96},
                "files_sha256": {p.relative_to(output).as_posix(): file_hash(p)
                                 for p in output.rglob("*") if p.is_file()}}
    write_json(output / "evidence-curriculum-manifest.json", manifest)
    with ZipFile(output.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(f"ONE INPUT ZIP: {output.with_suffix('.zip')}")
    print(f"KAGGLE CELL: {output / 'RUN_KAGGLE_CELL.py'}")
    print("Checkpoint included. Upload this ONE ZIP as a dataset; run only its cell. No training ran locally.")


if __name__ == "__main__":
    main()
