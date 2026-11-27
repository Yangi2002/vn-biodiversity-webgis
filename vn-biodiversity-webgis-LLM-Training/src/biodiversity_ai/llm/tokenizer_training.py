"""Train a new tokenizer only on the approved STAC_BOT train partition."""

import argparse
import json
from pathlib import Path

from biodiversity_ai.llm.training_data import (
    file_hash, iter_texts, load_approved_corpus, load_audited_corpus_for_tokenizer,
)


def train_tokenizer(corpus: Path, approval: Path | None, config_path: Path,
                    output: Path, quality_report: Path | None = None):
    from tokenizers import ByteLevelBPETokenizer

    if output.exists():
        raise FileExistsError(f"Refusing to overwrite tokenizer: {output}")
    if bool(approval) == bool(quality_report):
        raise ValueError("Provide exactly one of approval or quality_report")
    report = (load_approved_corpus(corpus, approval) if approval else
              load_audited_corpus_for_tokenizer(corpus, quality_report))
    config = json.loads(config_path.read_text(encoding="utf-8"))["tokenizer"]
    if config["initialization"] != "train_from_corpus" or config["training_partition"] != "train":
        raise ValueError("Tokenizer must train only on approved train data")
    tokenizer = ByteLevelBPETokenizer(add_prefix_space=False, lowercase=False)
    tokenizer.train_from_iterator(
        iter_texts(corpus / "train" / "pretraining.jsonl"),
        vocab_size=config["target_vocab_size"], min_frequency=2,
        special_tokens=config["special_tokens"],
    )
    counts = {}
    for partition in ("train", "validation"):
        documents = tokens = 0
        for text in iter_texts(corpus / partition / "pretraining.jsonl"):
            documents += 1
            tokens += len(tokenizer.encode(text, add_special_tokens=False).ids)
        counts[partition] = {"documents": documents, "tokens": tokens}
    output.mkdir(parents=True, exist_ok=False)
    tokenizer.save(str(output / "tokenizer.json"))
    manifest = {"model_id": "stac-bot", "initialization": "train_partition_only",
                "corpus_review": "training_approved" if approval else "automated_quality_for_tokenizer_only",
                "corpus_output_sha256": report["output_sha256"],
                "config_sha256": file_hash(config_path), "vocab_size": tokenizer.get_vocab_size(),
                "partition_counts": counts, "tokenizer_sha256": file_hash(output / "tokenizer.json")}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-directory", type=Path, required=True)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--quality-report", type=Path)
    parser.add_argument("--config", type=Path, default=Path("configs/transformer.json"))
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(train_tokenizer(args.corpus_directory, args.approval,
                                     args.config, args.output_directory,
                                     args.quality_report), indent=2))


if __name__ == "__main__":
    main()
