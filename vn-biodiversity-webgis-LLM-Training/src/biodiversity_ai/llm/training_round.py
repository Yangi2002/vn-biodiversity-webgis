"""One explicit AI02-AI05 run using native checkpoints. Prints a plan by default."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil
from zipfile import ZipFile, ZIP_DEFLATED


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project-root", "dataset-directory", "corpus-directory", "tokenizer-directory",
                 "train-review", "validation-review", "checkpoint", "output-directory"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--pretrain-steps", type=int, default=0,
                        help="Absolute target step when continuing pretraining; 0 skips this stage")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--execute", action="store_true", help="Actually prepare, train and evaluate")
    parser.add_argument("--allow-corpus-transition", action="store_true")
    args = parser.parse_args()
    config = args.project_root / "configs/transformer.json"
    registry = args.project_root / "configs/scientific-sources.json"
    tokenizer = args.tokenizer_directory / "tokenizer.json"
    for path in (config, registry, tokenizer, args.train_review, args.validation_review, args.checkpoint):
        if not path.is_file():
            parser.error(f"Missing input: {path}")
    if args.output_directory.exists():
        parser.error("Use a new output directory; existing experiments are immutable")
    archive_path = args.output_directory.with_name(args.output_directory.name + ".zip")
    if archive_path.exists():
        parser.error(f"Archive already exists: {archive_path}")
    if args.baseline is not None and not args.baseline.is_file():
        parser.error(f"Missing baseline: {args.baseline}")
    if args.pretrain_steps < 0 or args.epochs < 1:
        parser.error("Invalid training budget")
    if args.pretrain_steps and (args.approval is None or not args.approval.is_file()):
        parser.error("Continuing pretraining requires --approval")
    if args.allow_corpus_transition and not args.pretrain_steps:
        parser.error("Corpus transitions require an explicit pretraining continuation budget")
    context = json.loads(config.read_text(encoding="utf-8"))["generator"]["context_length"]
    destination = args.output_directory
    checkpoint = args.checkpoint
    commands = []

    def add(module, *arguments):
        commands.append([sys.executable, "-m", module, *(str(a) for a in arguments)])

    add("biodiversity_ai.assistant.corpus.source_coverage",
        "--dataset-directory", args.dataset_directory, "--corpus-directory", args.corpus_directory,
        "--project-root", args.project_root, "--registry", registry, "--tokenizer", tokenizer,
        "--output", destination / "source-coverage.json")
    add("biodiversity_ai.llm.instruction_data", "--train", args.train_review,
        "--validation", args.validation_review, "--tokenizer", tokenizer,
        "--context-length", context, "--output-directory", destination / "sft-data")
    if args.pretrain_steps:
        add("biodiversity_ai.llm.pretrain", "--corpus-directory", args.corpus_directory,
            "--approval", args.approval, "--tokenizer-directory", args.tokenizer_directory,
            "--config", config, "--resume", checkpoint, "--max-steps", args.pretrain_steps,
            "--learning-rate", "0.0001", "--evaluate-every", 250, "--save-every", 250,
            "--device", args.device, "--output-directory", destination / "pretraining")
        if args.allow_corpus_transition:
            commands[-1].append("--allow-corpus-transition")
        checkpoint = destination / "pretraining/best.pt"
    add("biodiversity_ai.llm.instruction_training", "train", "--checkpoint", checkpoint,
        "--config", config, "--tokenizer", tokenizer, "--corpus-directory", args.corpus_directory,
        "--dataset-directory", destination / "sft-data", "--epochs", args.epochs,
        "--device", args.device, "--output-directory", destination / "sft")
    baseline = args.baseline or checkpoint
    add("biodiversity_ai.assistant.evaluation.transformer_retrieval",
        "--dataset-directory", args.dataset_directory, "--input", destination / "sft-data/validation.jsonl",
        "--tokenizer", tokenizer, "--context-length", context,
        "--output-directory", destination / "retrieval")
    for mode, input_path in [("provided", destination / "sft-data/validation.jsonl"),
                             ("retrieved", destination / "retrieval/retrieved-input.jsonl")]:
        extra = ["--retrieval-manifest", destination / "retrieval/manifest.json"] if mode == "retrieved" else []
        add("biodiversity_ai.llm.instruction_training", "evaluate",
            "--checkpoint", destination / "sft/best.pt", "--baseline", baseline,
            "--config", config, "--tokenizer", tokenizer, "--input", input_path,
            "--evidence-mode", mode, "--device", args.device,
            "--output-directory", destination / f"evaluation-{mode}", *extra)
    if not args.execute:
        print(json.dumps({"status": "plan_only_no_training", "commands": commands}, indent=2))
        return
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(args.project_root / "src") + os.pathsep + environment.get("PYTHONPATH", "")
    for command in commands:
        subprocess.run(command, check=True, env=environment)
    shutil.copyfile(config, destination / "transformer.json")
    shutil.copyfile(tokenizer, destination / "tokenizer.json")
    shutil.copyfile(baseline, destination / "baseline.pt")
    (destination / "round-summary.json").write_text(json.dumps({
        "status": "awaiting_factuality_review", "commands": commands, "test_used": False,
        "retrieval_strategy": "bm25", "release_ready": False,
    }, indent=2), encoding="utf-8")
    from biodiversity_ai.llm.training_data import file_hash
    checksums = {str(path.relative_to(destination)): file_hash(path)
                 for path in destination.rglob("*") if path.is_file()}
    (destination / "checksums.json").write_text(json.dumps(checksums, indent=2), encoding="utf-8")
    with ZipFile(archive_path, "x", compression=ZIP_DEFLATED) as archive:
        for path in destination.rglob("*"):
            if path.is_file():
                archive.write(path, str(path.relative_to(destination)))
    print(f"Saved research artifacts (not a public release): {archive_path}")


if __name__ == "__main__":
    main()
