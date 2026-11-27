"""Compare source claims with local raw, exported and tokenized snapshots; no network."""

import argparse
from collections import Counter
import json
from pathlib import Path

from biodiversity_ai.llm.instruction_data import read_jsonl
from biodiversity_ai.llm.training_data import file_hash


def coverage(dataset, corpus, registry, project_root, tokenizer_path=None):
    tokenizer = None
    if tokenizer_path:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(tokenizer_path))
    stages, hashes = {}, {}
    for part in ("train", "validation", "test"):
        input_path = dataset / part / "documents.jsonl"
        exported_path = corpus / part / "pretraining.jsonl"
        raw, exported, tokens = Counter(), Counter(), Counter()
        hashes[str(input_path)] = file_hash(input_path)
        for row in read_jsonl(input_path):
            raw[row["source_name"]] += 1
        if exported_path.is_file():
            hashes[str(exported_path)] = file_hash(exported_path)
            for row in read_jsonl(exported_path):
                source = row["source_name"]
                exported[source] += 1
                if tokenizer:
                    tokens[source] += len(tokenizer.encode(row["text"], add_special_tokens=False).ids)
        stages[part] = {source: {"input_documents": raw[source],
                                 "exported_documents": exported[source],
                                 "text_tokens_without_eos": tokens[source] if tokenizer else None}
                        for source in sorted(raw.keys() | exported.keys())}
    declared = json.loads(registry.read_text(encoding="utf-8"))
    candidates = []
    for source in [*declared.get("datasets", []), *declared.get("narrative_candidates", [])]:
        entry = {"name": source["name"], "declared_ingested": source.get("ingested", False),
                 "data_kind": source.get("data_kind", "narrative_candidate"),
                 "ingestion_verified": False, "records": 0,
                 "narrative_pretraining_approved": source.get("narrative_pretraining_approved", False)}
        manifest_name = source.get("ingestion_manifest")
        if manifest_name:
            manifest_path = (project_root / manifest_name).resolve()
            if not manifest_path.is_relative_to(project_root.resolve()):
                raise ValueError("Ingestion manifest escapes project root")
            if manifest_path.is_file():
                metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
                records_path = manifest_path.parent / "occurrences.jsonl"
                dataset_key = source.get("gbif_dataset_key")
                matching = [r for r in metadata.get("datasets", []) if r.get("dataset_key") == dataset_key]
                valid = (records_path.is_file() and metadata.get("occurrences_sha256")
                         == file_hash(records_path))
                entry.update(ingestion_verified=bool(valid and matching),
                             records=sum(r.get("retrieved", 0) for r in matching) if valid else 0,
                             manifest_sha256=file_hash(manifest_path))
        candidates.append(entry)
    return {"snapshots": hashes, "registry_sha256": file_hash(registry),
            "tokenizer_sha256": file_hash(tokenizer_path) if tokenizer_path else None,
            "by_partition_and_source": stages, "registry_sources": candidates,
            "training_performed": False,
            "limitations": ["Exported text is not proof a checkpoint trained on it.",
                             "Registered URLs are not ingested documents.",
                             "Occurrence records and publication metadata are not narrative full text.",
                             "Token counts exclude EOS and document-block overlap."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-directory", type=Path, required=True)
    parser.add_argument("--corpus-directory", type=Path, required=True)
    parser.add_argument("--registry", type=Path, default=Path("configs/scientific-sources.json"))
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--tokenizer", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = coverage(args.dataset_directory, args.corpus_directory, args.registry,
                      args.project_root, args.tokenizer)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
