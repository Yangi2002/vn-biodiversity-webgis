"""Review and package existing inputs, without training, downloading, or old weights."""

import argparse
import hashlib
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZipFile, ZIP_DEFLATED

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.instruction_data import entities, read_jsonl, screening_reasons
from biodiversity_ai.llm.training_data import file_hash, records_hash


def review(root):
    corpus = root / "artifacts/pretraining/corpus-v3"
    tokenizer = root / "artifacts/pretraining/tokenizer-v1"
    audit = json.loads((corpus / "audit-report.json").read_text(encoding="utf-8"))
    manifest = json.loads((tokenizer / "manifest.json").read_text(encoding="utf-8"))
    config = root / "configs/transformer.json"
    settings = json.loads(config.read_text(encoding="utf-8"))
    if (audit["status"] != "exported_pending_manual_quality_review"
            or audit.get("cross_partition_leakage")
            or settings["generator"]["initialization"] != "random_weights"
            or settings["generator"]["pretrained_checkpoint"] is not None):
        raise ValueError("Invalid corpus export or random-weight configuration")
    for part in ("train", "validation", "test"):
        if file_hash(corpus / part / "pretraining.jsonl") != audit["output_sha256"][part]:
            raise ValueError(f"Corpus hash mismatch: {part}")
    if (manifest["corpus_output_sha256"] != audit["output_sha256"]
            or manifest["config_sha256"] != file_hash(config)
            or manifest["tokenizer_sha256"] != file_hash(tokenizer / "tokenizer.json")):
        raise ValueError("Tokenizer/corpus/config hashes differ")
    rows, counts, excluded = {}, {}, []
    for part, name in [("train", "train-v2-curated-review-v2.jsonl"),
                       ("validation", "validation-v2-review.jsonl")]:
        path = root / "artifacts/sft/v0.1.0" / name
        rows[part] = list(read_jsonl(path))
        if not rows[part] or any(r.get("partition", part) != part for r in rows[part]):
            raise ValueError(f"Empty or mislabeled SFT partition: {part}")
        accepted = [r for r in rows[part] if not screening_reasons(r)]
        if not accepted:
            raise ValueError(f"No accepted SFT examples: {part}")
        reasons = Counter()
        for row in rows[part]:
            why = screening_reasons(row)
            reasons.update(why)
            if why:
                excluded.append({"partition": part, "example_id": row["example_id"], "reasons": why})
        counts[part] = {"input": len(rows[part]), "screening_pass": len(accepted),
                        "exclusion_reasons": dict(reasons), "input_sha256": file_hash(path)}
    train_entities = set().union(*(entities(r) for r in rows["train"]))
    val_entities = set().union(*(entities(r) for r in rows["validation"]))
    pretrain_entities = {r["entity_id"] for r in read_jsonl(corpus / "train/pretraining.jsonl")}
    if train_entities & val_entities or pretrain_entities & val_entities:
        raise ValueError("SFT validation entity leakage")
    ids = [r["example_id"] for part in rows.values() for r in part]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate SFT example IDs")
    questions = lambda part: {" ".join(r["question"].casefold().split()) for r in rows[part]}
    if questions("train") & questions("validation"):
        raise ValueError("SFT train/validation question overlap")
    for part in ("train", "validation", "test"):
        for filename in ("documents.jsonl", "examples.jsonl"):
            if not (root / "datasets/v0.1.0" / part / filename).is_file():
                raise FileNotFoundError(f"Missing dataset partition: {part}/{filename}")
    # If available, use the real tokenizer and preparation code to verify context too.
    context_review = {"status": "deferred_to_notebook_before_pretraining"}
    try:
        import tokenizers  # noqa: F401
    except ImportError:
        pass
    else:
        import tempfile
        from biodiversity_ai.llm.instruction_data import prepare
        with tempfile.TemporaryDirectory() as temporary:
            prepared = prepare(root / "artifacts/sft/v0.1.0/train-v2-curated-review-v2.jsonl",
                               root / "artifacts/sft/v0.1.0/validation-v2-review.jsonl",
                               tokenizer / "tokenizer.json", Path(temporary) / "sft",
                               settings["generator"]["context_length"])
        if prepared["status"] != "ready_for_training":
            raise ValueError("Empty SFT partition after context filtering")
        context_review = prepared
    return {"status": "automated_review_passed", "sft": counts, "excluded": excluded,
            "sft_context_review": context_review,
            "token_inventory": manifest["partition_counts"],
            "corpus_audit_sha256": file_hash(corpus / "audit-report.json"),
            "corpus_training_approval": "requires_explicit_owner_flag",
            "limitations": ["Small domain corpus; not a general-language pretraining corpus.",
                            "Automated screening is not scientific factuality review.",
                            "Default 4000 steps is a research budget, not evidence of convergence.",
                            "Validation is used for selection; no final-test evaluation is run."]}


def notebook():
    code = '''from pathlib import Path
import json, os, subprocess, sys
import torch
assert torch.cuda.is_available(), "Enable GPU before Run All"
roots = [p.parent for p in Path('/kaggle/input').rglob('bundle-manifest.json')
         if (p.parent / 'src/biodiversity_ai/llm/fresh_training.py').is_file()]
repair_roots = [p for p in roots if json.loads((p / 'bundle-manifest.json').read_text(encoding='utf-8')).get('repair_source')]
roots = repair_roots or roots
assert len(roots) == 1, f'Attach exactly one NEW fresh-training bundle: {roots}'
root = roots[0]
sys.path.insert(0, str(root / 'src'))
from biodiversity_ai.llm.fresh_training import verify_bundle
manifest = verify_bundle(root)
try:
    import tokenizers
except ImportError:
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'tokenizers>=0.20,<1'], check=True)
environment = dict(os.environ, PYTHONPATH=str(root / 'src'))
repair = manifest.get('repair_source')
if repair:
    candidates = []
    for p in Path('/kaggle/input').rglob('round-summary.json'):
        summary = json.loads(p.read_text(encoding='utf-8'))
        if (summary.get('candidate_sha256') == repair['candidate_sha256']
                and summary.get('pretraining_sha256') == repair['pretraining_sha256']
                and (p.parent / 'pretraining/best.pt').is_file()
                and (p.parent / 'sft/best.pt').is_file()):
            candidates.append(p.parent)
    assert len(candidates) == 1, f'Attach the preserved ORIGINAL research ZIP as a dataset: {candidates}'
    module = 'biodiversity_ai.llm.repair_training'
    extra = ['--research-directory', str(candidates[0])]
    destination = '/kaggle/working/STAC_BOT-repair-v2'
else:
    module = 'biodiversity_ai.llm.fresh_training'
    extra = []
    destination = '/kaggle/working/STAC_BOT-fresh-v1'
subprocess.run([sys.executable, '-u', '-m', module,
                '--bundle', str(root), '--output', destination, '--execute', *extra],
               env=environment, check=True)
from IPython.display import FileLink, display
display(FileLink(destination + '.zip'))
'''
    return {"nbformat": 4, "nbformat_minor": 5,
            "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
            "cells": [{"cell_type": "markdown", "id": "description", "metadata": {},
                       "source": ["# NEW STAC_BOT: random weights → pretraining → SFT → validation\n",
                                  "Attach the NEW bundle, enable GPU, then Run All. No old checkpoint is used.\n",
                                  "Outputs are research artifacts; factuality review remains required.\n"]},
                      {"cell_type": "code", "id": "fresh-training", "metadata": {},
                       "execution_count": None, "outputs": [], "source": code.splitlines(keepends=True)}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=4000)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--review-only", action="store_true")
    parser.add_argument("--research-archive", type=Path,
                        help="Preserved fresh-run output ZIP; bind pretraining/SFT hashes for an explicit repair run")
    parser.add_argument("--approve-corpus", action="store_true",
                        help="Owner accepts this exact existing corpus for a research training run; not expert certification")
    args = parser.parse_args()
    if min(args.steps, args.epochs, args.batch_size) < 1:
        parser.error("Training budgets must be positive")
    root = args.project_root.resolve()
    report = review(root)
    repair_source = None
    if args.research_archive:
        with ZipFile(args.research_archive) as archive:
            summary = json.loads(archive.read("round-summary.json"))
            checksums = json.loads(archive.read("checksums.json"))
            for name, key in [("pretraining/best.pt", "pretraining_sha256"), ("sft/best.pt", "candidate_sha256")]:
                digest = hashlib.sha256()
                with archive.open(name) as stream:
                    for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                        digest.update(block)
                if digest.hexdigest() != summary[key] or digest.hexdigest() != checksums[name]:
                    raise ValueError(f"Research archive hash mismatch: {name}")
            pretrain = json.loads(archive.read("pretraining/manifest.json"))
            sft = json.loads(archive.read("sft/manifest.json"))
            if (pretrain.get("initialization") != "random_weights"
                    or pretrain.get("resume_checkpoint_sha256") is not None
                    or sft["parent_checkpoint_sha256"] != summary["pretraining_sha256"]
                    or pretrain["tokenizer_sha256"] != file_hash(root / "artifacts/pretraining/tokenizer-v1/tokenizer.json")
                    or pretrain["config_sha256"] != file_hash(root / "configs/transformer.json")):
                raise ValueError("Research checkpoint lineage/config/tokenizer mismatch")
            validation_hash = hashlib.sha256(archive.read("sft-data/validation.jsonl")).hexdigest()
            if validation_hash != checksums["sft-data/validation.jsonl"]:
                raise ValueError("Research validation hash mismatch")
            repair_source = {"pretraining_sha256": summary["pretraining_sha256"],
                             "candidate_sha256": summary["candidate_sha256"],
                             "validation_sha256": validation_hash,
                             "validation_records_sha256": records_hash(json.loads(l) for l in archive.read("sft-data/validation.jsonl").decode("utf-8").splitlines() if l.strip()),
                             "archive_filename": args.research_archive.name}
        report["repair_source"] = repair_source
    print(json.dumps({k: v for k, v in report.items() if k != "excluded"},
                     ensure_ascii=False, indent=2))
    if args.review_only:
        return
    if not args.approve_corpus:
        parser.error("No bundle written. Use --approve-corpus only to accept the reviewed existing corpus for research training.")
    name = ("stac-bot-repair-" if repair_source else "stac-bot-fresh-") + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = root / "artifacts/kaggle" / name
    output.mkdir(parents=True, exist_ok=False)
    for source, target in [("src", "src"), ("configs", "configs"),
                           ("artifacts/pretraining/corpus-v3", "corpus-v3"),
                           ("artifacts/pretraining/tokenizer-v1", "tokenizer-v1"),
                           ("datasets/v0.1.0", "datasets/v0.1.0")]:
        shutil.copytree(root / source, output / target,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("pyproject.toml", "README.md"):
        shutil.copyfile(root / name, output / name)
    (output / "sft").mkdir()
    for source, target in [("train-v2-curated-review-v2.jsonl", "train.jsonl"),
                           ("validation-v2-review.jsonl", "validation.jsonl")]:
        shutil.copyfile(root / "artifacts/sft/v0.1.0" / source, output / "sft" / target)
    approval = {"approved_for_training": True, "report_sha256": report["corpus_audit_sha256"],
                "reviewer": "Dataset owner invoking --approve-corpus",
                "quality_review_notes": "Owner explicitly accepts the existing snapshot for research training. Automated review is recorded separately; no comprehensive manual scientific review is asserted."}
    def write(name, value):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    write("training-approval.json", approval)
    write("data-review.json", report)
    notebook_name = "STAC_BOT-repair-training.ipynb" if repair_source else "STAC_BOT-fresh-training.ipynb"
    book = notebook()
    if repair_source:
        book["cells"][0]["source"] = ["# STAC_BOT repair: retune preserved pretraining and compare with original SFT\n",
                                      "Attach this NEW repair bundle AND the original research output dataset.\n",
                                      "Original checkpoints remain unchanged; raw and controlled decoding are compared.\n"]
    write(notebook_name, book)
    if any(output.rglob("*.pt")) or any(output.rglob("*.safetensors")):
        raise ValueError("Refusing to package pretrained weights")
    bundle_manifest = {"initialization": "random_weights", "old_checkpoint_used": bool(repair_source),
          "run_type": "research_repair_v2" if repair_source else "fresh_training",
          "budget": {"steps": args.steps, "epochs": args.epochs, "batch_size": args.batch_size},
          "files_sha256": {p.relative_to(output).as_posix(): file_hash(p)
                           for p in output.rglob("*") if p.is_file()}}
    if repair_source:
        bundle_manifest["repair_source"] = repair_source
    write("bundle-manifest.json", bundle_manifest)
    archive_path = output.with_suffix(".zip")
    with ZipFile(archive_path, "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(f"NEW BUNDLE: {archive_path}")
    print(f"IMPORT NOTEBOOK: {output / notebook_name}")
    print("Upload ZIP as a NEW Kaggle dataset; import this notebook; attach that dataset; enable GPU; Run All.")
    print("No model was trained locally. No old checkpoint was packaged.")
    if repair_source:
        print("Also attach the ORIGINAL research output ZIP as a separate Kaggle dataset. Pretraining is reused, not rerun.")


if __name__ == "__main__":
    main()
