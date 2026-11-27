"""Retune from the preserved fresh-run pretrainer; compare against its failed SFT."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.fresh_training import verify_bundle
from biodiversity_ai.llm.training_data import file_hash, records_hash
from biodiversity_ai.llm.instruction_data import read_jsonl


def repair_commands(root, research, output, epochs=2):
    config = root / "configs/transformer.json"
    tokenizer = root / "tokenizer-v1/tokenizer.json"
    context = json.loads(config.read_text(encoding="utf-8"))["generator"]["context_length"]
    plan = []

    def add(module, *args):
        plan.append([sys.executable, "-u", "-m", module, *map(str, args)])

    add("biodiversity_ai.llm.instruction_data", "--train", root / "sft/train.jsonl",
        "--validation", root / "sft/validation.jsonl", "--tokenizer", tokenizer,
        "--context-length", context, "--grounded-only", "--output-directory", output / "sft-data")
    add("biodiversity_ai.llm.instruction_training", "train",
        "--checkpoint", research / "pretraining/best.pt", "--config", config,
        "--tokenizer", tokenizer, "--corpus-directory", root / "corpus-v3",
        "--dataset-directory", output / "sft-data", "--epochs", epochs,
        "--batch-size", 4, "--learning-rate", 1e-5, "--device", "cuda",
        "--output-directory", output / "sft")
    add("biodiversity_ai.assistant.evaluation.transformer_retrieval",
        "--dataset-directory", root / "datasets/v0.1.0",
        "--input", output / "sft-data/validation.jsonl", "--tokenizer", tokenizer,
        "--context-length", context, "--output-directory", output / "retrieval")
    for mode, source in [("provided", output / "sft-data/validation.jsonl"),
                         ("retrieved", output / "retrieval/retrieved-input.jsonl")]:
        for decoding, ngram, penalty in [("raw", 0, 1), ("controlled", 4, 1.1)]:
            extra = (["--retrieval-manifest", output / "retrieval/manifest.json"]
                     if mode == "retrieved" else [])
            add("biodiversity_ai.llm.instruction_training", "evaluate",
                "--checkpoint", output / "sft/best.pt", "--baseline", research / "sft/best.pt",
                "--config", config, "--tokenizer", tokenizer, "--input", source,
                "--partition", "validation", "--evidence-mode", mode,
                "--no-repeat-ngram-size", ngram, "--repetition-penalty", penalty,
                "--device", "cuda", "--output-directory", output / f"evaluation-{mode}-{decoding}", *extra)
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--research-directory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    root, research, output = args.bundle.resolve(), args.research_directory.resolve(), args.output.resolve()
    manifest = verify_bundle(root)
    repair = manifest["repair_source"]
    for name, key in [("pretraining/best.pt", "pretraining_sha256"), ("sft/best.pt", "candidate_sha256")]:
        if file_hash(research / name) != repair[key]:
            raise ValueError(f"Wrong preserved research checkpoint: {name}")
    if file_hash(research / "sft-data/validation.jsonl") != repair["validation_sha256"]:
        raise ValueError("Wrong research validation snapshot")
    plan = repair_commands(root, research, output, manifest["budget"]["epochs"])
    if not args.execute:
        print(json.dumps(plan, indent=2))
        return
    if (output.exists() or output.with_suffix(".zip").exists()
            or output.is_relative_to(root) or output.is_relative_to(research)):
        raise ValueError("Use a new output outside both preserved inputs")
    import torch
    if not torch.cuda.is_available():
        raise ValueError("Enable Kaggle GPU")
    environment = dict(os.environ, PYTHONPATH=str(root / "src"))
    output.mkdir(parents=True)
    (output / "execution-plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    for index, command in enumerate(plan):
        print(subprocess.list2cmdline(command), flush=True)
        subprocess.run(command, env=environment, check=True)
        if index == 0:
            data = json.loads((output / "sft-data/manifest.json").read_text(encoding="utf-8"))
            if (data["status"] != "ready_for_training"
                    or records_hash(read_jsonl(output / "sft-data/validation.jsonl")) != repair["validation_records_sha256"]):
                raise ValueError("SFT empty or validation changed; no training started")
    for source, name in [(root / "configs/transformer.json", "transformer.json"),
                         (root / "tokenizer-v1/tokenizer.json", "tokenizer.json"),
                         (root / "bundle-manifest.json", "input-bundle-manifest.json")]:
        shutil.copyfile(source, output / name)
    summary = {"status": "awaiting_factuality_review", "run_type": "research_repair_v2",
               "parent_pretraining_sha256": repair["pretraining_sha256"],
               "comparison_sft_sha256": repair["candidate_sha256"],
               "candidate_sha256": file_hash(output / "sft/best.pt"),
               "test_used": False, "quality_established": False,
               "guarded_answers_are_not_model_accuracy": True}
    (output / "round-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    checksums = {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()}
    (output / "checksums.json").write_text(json.dumps(checksums, indent=2), encoding="utf-8")
    with ZipFile(output.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as archive:
        for p in output.rglob("*"):
            if p.is_file():
                archive.write(p, p.relative_to(output).as_posix())
    print(f"Saved repair candidate; original checkpoints untouched: {output.with_suffix('.zip')}")


if __name__ == "__main__":
    main()
