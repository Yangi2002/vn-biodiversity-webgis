"""Import explicitly supplied narrative text, not URLs or occurrence metadata."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from biodiversity_ai.assistant.corpus.prepare_pretraining import normalized_text, digest, write_jsonl
from biodiversity_ai.llm.instruction_data import read_jsonl
from biodiversity_ai.llm.training_data import file_hash


def import_narrative(input_path, base_dataset, output):
    if output.exists():
        raise FileExistsError(output)
    locked = {}
    existing_ids = set()
    for part in ("train", "validation", "test"):
        for row in read_jsonl(base_dataset / part / "documents.jsonl"):
            entity = row["entity_id"]
            if entity in locked and locked[entity] != part:
                raise ValueError("Existing dataset already has entity leakage")
            locked[entity] = part
            existing_ids.add(row["document_id"])
    selected = {p: [] for p in ("train", "validation", "test")}
    approvals, seen_text, source_counts = [], {}, Counter()
    input_rows = list(read_jsonl(input_path))
    group_partitions = {}
    for row in input_rows:
        part = locked.get(row.get("entity_id"))
        group = row.get("split_group")
        if part and group:
            if group in group_partitions and group_partitions[group] != part:
                raise ValueError("Related narrative group crosses existing partitions")
            group_partitions[group] = part
    for row in input_rows:
        for field in ("document_id", "entity_id", "source_name", "source_url", "text",
                      "reviewer", "rights_evidence"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise ValueError(f"Missing {field} in narrative input")
        if row.get("content_kind") != "narrative" or row.get("approved_for_pretraining") is not True:
            raise ValueError("Only explicitly approved narrative text can be imported")
        if row["document_id"] in existing_ids:
            raise ValueError(f"Duplicate document id: {row['document_id']}")
        existing_ids.add(row["document_id"])
        text = normalized_text(row["text"])
        if len(text) < 80 or "\ufffd" in text or "metadata only" in text.casefold():
            raise ValueError(f"Invalid narrative: {row['document_id']}")
        entity = row["entity_id"]
        part = locked.get(entity)
        if part is None:
            # New source entities are grouped before deterministic splitting.
            group = row.get("split_group")
            if not isinstance(group, str) or not group.strip():
                raise ValueError("New entities require a stable split_group (e.g. article/work ID)")
            bucket = int(hashlib.sha256(group.encode()).hexdigest()[:8], 16) % 100
            part = group_partitions.get(group) or (
                "train" if bucket < 80 else "validation" if bucket < 90 else "test")
            group_partitions[group] = part
            locked[entity] = part
        group = row.get("split_group")
        if group:
            if group in group_partitions and group_partitions[group] != part:
                raise ValueError("Related narrative group crosses partitions")
            group_partitions[group] = part
        if row.get("partition", part) != part:
            raise ValueError("Cannot move an existing entity to another partition")
        text_hash = digest(text)
        if text_hash in seen_text:
            raise ValueError("Duplicate narrative text; deduplicate and review before import")
        seen_text[text_hash] = part
        selected[part].append({"document_id": row["document_id"], "entity_id": entity,
                               "title": row.get("title", row["document_id"]),
                               "entity_type": row.get("entity_type", "document"),
                               "content_hash": text_hash,
                               "content": text, "section": row.get("section", "description"),
                               "source_name": row["source_name"], "source_url": row["source_url"],
                               "metadata": {**row.get("metadata", {}),
                                            "content_kind": "narrative",
                                            "license": row.get("license"),
                                            "retrieved_at": row.get("retrieved_at")}})
        approvals.append({"document_id": row["document_id"], "content_sha256": text_hash,
                          "approved_for_pretraining": True, "reviewer": row["reviewer"],
                          "rights_evidence": row["rights_evidence"],
                          "conditions": row.get("conditions", "")})
        source_counts[row["source_name"]] += 1
    if not approvals:
        raise ValueError("Narrative input is empty")
    output.mkdir(parents=True)
    for part, rows in selected.items():
        (output / part).mkdir()
        write_jsonl(output / part / "documents.jsonl", rows)
    write_jsonl(output / "rights-approvals.jsonl", approvals)
    report = {"status": "imported_not_trained", "input_sha256": file_hash(input_path),
              "base_partition_hashes": {p: file_hash(base_dataset / p / "documents.jsonl") for p in selected},
              "output_sha256": {p: file_hash(output / p / "documents.jsonl") for p in selected},
              "sources": dict(source_counts), "counts": {p: len(r) for p, r in selected.items()},
              "limitations": ["Importer preserves supplied rights attestations; does not grant rights.",
                              "Entity aliases and related publications require review before lock."]}
    (output / "manifest.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--base-dataset", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(import_narrative(args.input, args.base_dataset, args.output_directory), indent=2))


if __name__ == "__main__":
    main()
