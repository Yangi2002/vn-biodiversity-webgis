"""Fresh random-weight pretraining -> native SFT -> validation, with no old weights."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.training_data import file_hash, load_approved_corpus


def verify_bundle(root):
    manifest = json.loads((root / "bundle-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("initialization") != "random_weights":
        raise ValueError("Not a fresh-training bundle")
    for name, expected in manifest["files_sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path) != expected:
            raise ValueError(f"Bundle hash mismatch: {name}")
    if any(root.rglob("*.pt")) or any(root.rglob("*.safetensors")):
        raise ValueError("Fresh input bundle must not contain model checkpoints")
    load_approved_corpus(root / "corpus-v3", root / "training-approval.json")
    return manifest


def commands(root, output, steps, epochs, batch_size=4):
    config = root / "configs/transformer.json"
    tokenizer = root / "tokenizer-v1/tokenizer.json"
    corpus = root / "corpus-v3"
    context = json.loads(config.read_text(encoding="utf-8"))["generator"]["context_length"]
    result = []

    def add(module, *args):
        result.append([sys.executable, "-u", "-m", module, *map(str, args)])

    # Validate and tokenize SFT before spending GPU time on pretraining.
    add("biodiversity_ai.llm.instruction_data",
        "--train", root / "sft/train.jsonl", "--validation", root / "sft/validation.jsonl",
        "--tokenizer", tokenizer, "--context-length", context,
        "--output-directory", output / "sft-data")
    add("biodiversity_ai.llm.pretrain", "--corpus-directory", corpus,
        "--approval", root / "training-approval.json",
        "--tokenizer-directory", root / "tokenizer-v1", "--config", config,
        "--output-directory", output / "pretraining", "--device", "cuda",
        "--max-steps", steps, "--batch-size", batch_size,
        "--evaluate-every", 250, "--save-every", 1000)
    add("biodiversity_ai.llm.instruction_training", "train",
        "--checkpoint", output / "pretraining/best.pt", "--config", config,
        "--tokenizer", tokenizer, "--corpus-directory", corpus,
        "--dataset-directory", output / "sft-data", "--epochs", epochs,
        "--batch-size", batch_size, "--device", "cuda",
        "--output-directory", output / "sft")
    add("biodiversity_ai.assistant.evaluation.transformer_retrieval",
        "--dataset-directory", root / "datasets/v0.1.0",
        "--input", output / "sft-data/validation.jsonl", "--tokenizer", tokenizer,
        "--context-length", context, "--output-directory", output / "retrieval")
    for mode, source in [("provided", output / "sft-data/validation.jsonl"),
                         ("retrieved", output / "retrieval/retrieved-input.jsonl")]:
        extra = (["--retrieval-manifest", output / "retrieval/manifest.json"]
                 if mode == "retrieved" else [])
        add("biodiversity_ai.llm.instruction_training", "evaluate",
            "--checkpoint", output / "sft/best.pt",
            "--baseline", output / "pretraining/best.pt",
            "--config", config, "--tokenizer", tokenizer, "--input", source,
            "--partition", "validation", "--evidence-mode", mode,
            "--device", "cuda", "--output-directory", output / f"evaluation-{mode}", *extra)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    root, output = args.bundle.resolve(), args.output.resolve()
    manifest = verify_bundle(root)
    if manifest.get("repair_source"):
        raise ValueError("This is a repair bundle; run its generated repair notebook, not fresh pretraining")
    plan = commands(root, output, **manifest["budget"])
    if not args.execute:
        print(json.dumps({"status": "plan_only", "commands": plan}, indent=2))
        return
    if output.exists() or output.with_suffix(".zip").exists():
        raise FileExistsError(f"Use a new output directory: {output}")
    if output.is_relative_to(root):
        raise ValueError("Outputs must be outside the immutable input bundle")
    import torch
    if not torch.cuda.is_available():
        raise ValueError("Enable a Kaggle GPU; no training has started")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(root / "src")
    output.mkdir(parents=True)
    (output / "execution-plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    for index, command in enumerate(plan):
        print(subprocess.list2cmdline(command), flush=True)
        subprocess.run(command, env=environment, check=True)
        if index == 0:
            sft = json.loads((output / "sft-data/manifest.json").read_text(encoding="utf-8"))
            if sft["status"] != "ready_for_training":
                raise ValueError("Empty SFT partition after screening/context filtering; pretraining skipped")
    import shutil
    shutil.copyfile(root / "configs/transformer.json", output / "transformer.json")
    shutil.copyfile(root / "tokenizer-v1/tokenizer.json", output / "tokenizer.json")
    shutil.copyfile(root / "bundle-manifest.json", output / "input-bundle-manifest.json")
    pre = torch.load(output / "pretraining/best.pt", map_location="cpu", weights_only=True)
    sft = torch.load(output / "sft/best.pt", map_location="cpu", weights_only=True)
    if (pre["manifest"].get("initialization") != "random_weights"
            or pre["manifest"].get("resume_checkpoint_sha256") is not None
            or sft["manifest"].get("parent_checkpoint_sha256") != file_hash(output / "pretraining/best.pt")):
        raise ValueError("Checkpoint lineage failed")
    summary = {"status": "awaiting_factuality_review", "test_used_for_selection": False,
               "pretraining_sha256": file_hash(output / "pretraining/best.pt"),
               "candidate_sha256": file_hash(output / "sft/best.pt"),
               "selected_pretraining_step": pre["step"], "selected_sft_step": sft["step"],
               "sft_improved_over_parent": sft["step"] > 0,
               "quality_established": False, "retrieval": "bm25"}
    (output / "round-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    checksums = {p.relative_to(output).as_posix(): file_hash(p)
                 for p in output.rglob("*") if p.is_file()}
    (output / "checksums.json").write_text(json.dumps(checksums, indent=2), encoding="utf-8")
    archive_path = output.with_suffix(".zip")
    with ZipFile(archive_path, "x", compression=ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(f"Saved NEW model and validation artifacts: {archive_path}")


if __name__ == "__main__":
    main()
