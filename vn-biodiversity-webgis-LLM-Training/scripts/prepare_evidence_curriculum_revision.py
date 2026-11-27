"""Freeze curriculum-v1 as the baseline and prepare ONE bounded follow-up bundle."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.evidence_curriculum_data import make_partition, validate_partitions
from biodiversity_ai.llm.evidence_curriculum_revision import index_train_pairs, wrong_targets, weighted_wrong_targets
from biodiversity_ai.llm.evidence_value_focus import VERSION as VALUE_VERSION, encode_focused, short_train_examples
from biodiversity_ai.llm.evidence_reading import reading_cases
from biodiversity_ai.llm.instruction_data import encode_example
from biodiversity_ai.llm.training_data import file_hash, records_hash

KAGGLE_CELL = '''from pathlib import Path
from datetime import datetime, timezone
import importlib.util, json, os, subprocess, sys

def main():
    import torch
    from IPython.display import FileLink, display
    assert torch.cuda.is_available(), "Bật GPU trước khi chạy riêng cell này."
    roots = [p.parent for p in Path('/kaggle/input').rglob('evidence-curriculum-revision-manifest.json')
             if (p.parent / 'src/biodiversity_ai/llm/evidence_curriculum_revision.py').is_file()]
    assert len(roots) == 1, f'Cần đúng một dataset curriculum-revision: {roots}'
    root = roots[0]
    if importlib.util.find_spec('tokenizers') is None:
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'tokenizers>=0.20,<1'], check=True)
    output = Path('/kaggle/working') / ('STAC_BOT-curriculum-revision-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    manifest = json.loads((root / 'evidence-curriculum-revision-manifest.json').read_text(encoding='utf-8'))
    print('Input:', root, '\\nOutput:', output, '\\nBudget:', manifest['budget'], flush=True)
    environment = dict(os.environ, PYTHONPATH=str(root / 'src'), PYTHONUNBUFFERED='1')
    subprocess.run([sys.executable, '-u', '-m', 'biodiversity_ai.llm.evidence_curriculum_revision',
                    '--bundle', str(root), '--output', str(output), '--device', 'cuda', '--execute'],
                   env=environment, check=True)
    display(FileLink(str(output.with_suffix('.zip'))))

if __name__ == '__main__':
    main()
'''


def kaggle_cell(value_focused=False):
    return (KAGGLE_CELL.replace("evidence-curriculum-revision-manifest.json", "evidence-value-sft-manifest.json")
            .replace("STAC_BOT-curriculum-revision-", "STAC_BOT-evidence-value-sft-")
            if value_focused else KAGGLE_CELL)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def review_source(source_archive, value_groups=0):
    if not source_archive.is_file():
        raise FileNotFoundError(f"Select the existing STANDARD curriculum result ZIP: {source_archive}")
    with ZipFile(source_archive) as archive:
        summary = json.loads(archive.read("curriculum-summary.json"))
        original_input = json.loads(archive.read("input-manifest.json"))
        checksums = json.loads(archive.read("checksums.json"))
        if original_input.get("run_type") != "evidence_curriculum_sft_v1":
            raise ValueError("Choose the STANDARD curriculum result ZIP, not repair or small-learning")
        for name in ("best.pt", "transformer.json", "tokenizer.json", "curriculum-summary.json", "input-manifest.json"):
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != checksums.get(name):
                raise ValueError(f"Standard archive hash mismatch: {name}")
        if checksums["best.pt"] != summary["candidate_sha256"]:
            raise ValueError("Standard checkpoint identity mismatch")
        sizes = {}
        for part in ("train", "validation", "assessment"):
            count = original_input["data_audit"]["partitions"][part]["rows"]
            if count % 24 or count < 48:
                raise ValueError("Unknown standard curriculum group layout")
            sizes[part] = count // 24
        data = {part: make_partition(part, size, original_input["seed"]) for part, size in sizes.items()}
        audit = validate_partitions(data)
        if audit != original_input["data_audit"]:
            raise ValueError("Standard curriculum data changed; do not silently rebuild different splits")
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_str(archive.read("tokenizer.json").decode("utf-8"))
        config = json.loads(archive.read("transformer.json"))
    context = config["generator"]["context_length"]
    baseline_audit = audit
    added = short_train_examples(value_groups, original_input["seed"]) if value_groups else []
    if added:
        data["train"] = [*data["train"], *added]
        audit = validate_partitions(data)
    for rows in data.values():
        for row in rows:
            if encode_example(row, tokenizer, context) is None:
                raise ValueError(f"Over-context standard row: {row['example_id']}")
    pairs = index_train_pairs(data["train"])
    wrong_targets(data["train"], pairs, tokenizer, context)
    focus = {"enabled": bool(added), "value_weight": 4.0, "citation_weight": 2.0, "warmup_steps": 200}
    if added:
        for row in data["train"]:
            encode_focused(row, tokenizer, context, focus["value_weight"], focus["citation_weight"])
        weighted_wrong_targets(data["train"], pairs, tokenizer, context, focus)
    report = {"source_checkpoint_sha256": summary["candidate_sha256"], "source_archive_filename": source_archive.name,
              "parent_selected_step": summary["best_step"], "seed": original_input["seed"], "data_audit": audit,
              "standard_data_preserved": True, "assessment_was_previously_exposed": True,
              "training_executed": False, "source_checkpoint_included": True}
    if added:
        report.update({"baseline_data_audit": baseline_audit, "value_focus": focus,
                       "train_augmented": True, "validation_assessment_preserved": True,
                       "augmentation_audit": {"version": VALUE_VERSION, "rows": len(added),
                                              "records_sha256": records_hash(added),
                                              "evaluation_records_used_for_generation": False,
                                              "shared_value_vocabulary_allowed": True}})
    return report, data, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--research-archive", type=Path, required=True)
    parser.add_argument("--max-steps", type=int, default=600)
    parser.add_argument("--value-focused", action="store_true")
    parser.add_argument("--value-groups", type=int, default=64)
    parser.add_argument("--review-only", action="store_true")
    args = parser.parse_args()
    if args.max_steps < 200:
        parser.error("This bounded revision requires at least 200 steps before candidate selection")
    if args.value_focused and args.value_groups < 1:
        parser.error("Positive value-group count required")
    root = args.project_root.resolve()
    report, data, baseline_summary = review_source(args.research_archive, args.value_groups if args.value_focused else 0)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.review_only:
        return
    name = ("stac-bot-evidence-value-sft-" if args.value_focused else "stac-bot-curriculum-revision-") + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = root / "artifacts/kaggle" / name
    if output.exists() or output.with_suffix(".zip").exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    shutil.copytree(root / "src", output / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (output / "checkpoint").mkdir()
    (output / "curriculum").mkdir()
    with ZipFile(args.research_archive) as archive:
        for source, target in (("best.pt", "checkpoint/source.pt"), ("transformer.json", "transformer.json"), ("tokenizer.json", "tokenizer.json")):
            with archive.open(source) as original, (output / target).open("wb") as destination:
                shutil.copyfileobj(original, destination)
    if file_hash(output / "checkpoint/source.pt") != report["source_checkpoint_sha256"]:
        raise ValueError("Standard checkpoint changed during packaging")
    for part, rows in data.items():
        write_rows(output / f"curriculum/{part}.jsonl", rows)
    write_rows(output / "curriculum/exposed-regression.jsonl", reading_cases())
    write_json(output / "baseline-summary.json", baseline_summary)
    cell = kaggle_cell(args.value_focused)
    (output / "RUN_KAGGLE_CELL.py").write_text(cell, encoding="utf-8")
    manifest = {"run_type": "evidence_value_sft_v1" if args.value_focused else "evidence_curriculum_revision_v1", **report,
                "budget": {"max_steps": args.max_steps, "evaluate_every": 200, "minimum_selection_step": 200,
                           "batch_size": 8, "learning_rate": 0.00005, "max_new_tokens": 96,
                           "contrastive_weight": 0.2, "contrastive_margin": 0.3},
                "files_sha256": {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()}}
    marker = "evidence-value-sft-manifest.json" if args.value_focused else "evidence-curriculum-revision-manifest.json"
    write_json(output / marker, manifest)
    with ZipFile(output.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(f"ONE INPUT ZIP: {output.with_suffix('.zip')}")
    print(f"KAGGLE CELL: {output / 'RUN_KAGGLE_CELL.py'}")
    print("Standard checkpoint included. No second dataset required. Bundle preparation does not train a model.")


if __name__ == "__main__":
    main()
