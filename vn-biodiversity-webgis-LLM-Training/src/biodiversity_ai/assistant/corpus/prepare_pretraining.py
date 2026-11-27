"""Prepare STAC_BOT pretraining text from the existing partitioned corpus."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import unicodedata

from biodiversity_ai.assistant.corpus.source_review import source_templates, expand_source_review


PARTITIONS = ("train", "validation", "test")


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalized_text(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def read_rows(path):
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"Expected object at {path}:{number}")
                yield row


def write_jsonl(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def prepare(dataset, output, approvals_path=None, source_review_path=None, additional_datasets=()):
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite: {output}")
    approvals = {}
    if approvals_path:
        for row in read_rows(approvals_path):
            key = row["document_id"]
            if key in approvals:
                raise ValueError(f"Duplicate approval: {key}")
            approvals[key] = row

    documents = []
    input_hashes = {}
    identifiers = set()
    entity_partitions = defaultdict(set)
    content_partitions = defaultdict(set)
    sources = Counter()
    for source_index, source_dataset in enumerate((dataset, *additional_datasets)):
        for partition in PARTITIONS:
            path = source_dataset / partition / "documents.jsonl"
            input_hashes[f"{source_index}:{partition}"] = hashlib.sha256(path.read_bytes()).hexdigest()
            for row in read_rows(path):
                for field in ("document_id", "entity_id", "content", "source_name"):
                    if not isinstance(row.get(field), str) or not row[field].strip():
                        raise ValueError(f"Missing {field} in {path}")
                key = row["document_id"]
                if key in identifiers:
                    raise ValueError(f"Duplicate document_id: {key}")
                identifiers.add(key)
                text = normalized_text(row["content"])
                text_hash = digest(text)
                entity_partitions[row["entity_id"]].add(partition)
                content_partitions[text_hash].add(partition)
                sources[row["source_name"]] += 1
                documents.append((partition, row, text, text_hash))

    if source_review_path:
        group_decisions = expand_source_review(documents, list(read_rows(source_review_path)))
        # Explicit document decisions override source-wide approvals, including denials.
        approvals = {**group_decisions, **approvals}

    leaks = [{"kind": kind, "key": key, "partitions": sorted(parts)}
             for kind, groups in (("entity", entity_partitions), ("normalized_content", content_partitions))
             for key, parts in groups.items() if len(parts) > 1]
    counts = {part: Counter() for part in PARTITIONS}
    selected = {part: [] for part in PARTITIONS}
    source_counts = {part: defaultdict(Counter) for part in PARTITIONS}
    templates = []
    quarantine = []
    seen = set()
    for partition, row, text, text_hash in documents:
        key = row["document_id"]
        approval = approvals.get(key, {})
        counts[partition]["input_documents"] += 1
        source_counts[partition][row["source_name"]]["input_documents"] += 1
        counts[partition]["input_characters"] += len(text)
        if "\ufffd" in text:
            quarantine.append({"partition": partition, "document_id": key,
                               "entity_id": row["entity_id"], "source_url": row.get("source_url"),
                               "content": row["content"], "reason": "encoding_damage",
                               "action": "Exclude; recover from original source, do not guess missing characters."})
        templates.append({"document_id": key, "content_sha256": text_hash,
                          "partition": partition, "source_name": row["source_name"],
                          "source_url": row.get("source_url"), "approved_for_pretraining": False,
                          "reviewer": "", "rights_evidence": ""})
        reason = None
        if "\ufffd" in text:
            reason = "encoding_damage"
        elif row.get("section") == "references" or "metadata only" in text.casefold() or "metadata-only" in text.casefold():
            reason = "reference_or_metadata_only"
        elif len(text) < 80:
            reason = "too_short"
        elif not (approval.get("approved_for_pretraining") is True
                  and approval.get("content_sha256") == text_hash
                  and isinstance(approval.get("reviewer"), str) and approval["reviewer"].strip()
                  and isinstance(approval.get("rights_evidence"), str) and approval["rights_evidence"].strip()):
            reason = "rights_review_pending_or_stale"
        elif (partition, text_hash) in seen:
            reason = "duplicate_within_partition"
        if reason:
            counts[partition][reason] += 1
            source_counts[partition][row["source_name"]][reason] += 1
            continue
        seen.add((partition, text_hash))
        selected[partition].append({"document_id": key, "entity_id": row["entity_id"],
                                    "text": text, "content_sha256": text_hash,
                                    "source_name": row["source_name"], "source_url": row.get("source_url"),
                                    "metadata": row.get("metadata", {}),
                                    "rights_evidence": approval["rights_evidence"],
                                    "rights_conditions": approval.get("conditions", "")})
        counts[partition]["eligible_documents"] += 1
        source_counts[partition][row["source_name"]]["eligible_documents"] += 1
        counts[partition]["eligible_characters"] += len(text)

    export = bool(approvals_path or source_review_path) and not leaks and all(selected[p] for p in PARTITIONS)
    output.mkdir(parents=True, exist_ok=False)
    write_jsonl(output / "rights-review-template.jsonl", templates)
    write_jsonl(output / "source-review-template.jsonl", source_templates(documents))
    write_jsonl(output / "encoding-quarantine.jsonl", quarantine)
    output_hashes = {}
    if export:
        for partition, rows in selected.items():
            folder = output / partition
            folder.mkdir()
            target = folder / "pretraining.jsonl"
            write_jsonl(target, rows)
            output_hashes[partition] = hashlib.sha256(target.read_bytes()).hexdigest()
    report = {"status": "exported_pending_manual_quality_review" if export else "audit_only_export_blocked",
              "dataset_directory": str(dataset.resolve()), "input_sha256": input_hashes,
              "approvals_sha256": hashlib.sha256(approvals_path.read_bytes()).hexdigest() if approvals_path else None,
              "source_review_sha256": hashlib.sha256(source_review_path.read_bytes()).hexdigest() if source_review_path else None,
              "input_directories": [str(p.resolve()) for p in (dataset, *additional_datasets)],
              "entity_counts": {p: sum(p in parts for parts in entity_partitions.values()) for p in PARTITIONS},
              "output_sha256": output_hashes, "counts": counts, "sources": sources,
              "source_counts_by_partition": source_counts,
              "sources_scope": "sources counts inputs, not trained or exported documents",
              "export_blockers": (["missing_rights_decisions"] if not (approvals_path or source_review_path) else [])
                  + (["cross_partition_leakage"] if leaks else [])
                  + [f"empty_eligible_partition:{p}" for p in PARTITIONS if not selected[p]],
              "cross_partition_leakage": leaks,
              "token_count": None, "tokenizer_trained": False, "model_trained": False,
              "limitations": ["Character counts are not token counts.",
                              "Exact duplicate checks do not detect paraphrases or related publications.",
                              "Check SFT/evaluation overlap and rights evidence before dataset lock."]}
    report_path = output / "audit-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    quality_template = {
        "approved_for_training": False,
        "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        "reviewer": "",
        "quality_review_notes": "",
    }
    (output / "training-approval-template.json").write_text(
        json.dumps(quality_template, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-directory", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--approvals", type=Path)
    parser.add_argument("--source-review", type=Path)
    parser.add_argument("--additional-dataset", type=Path, action="append", default=[])
    args = parser.parse_args()
    report = prepare(args.dataset_directory, args.output_directory, args.approvals,
                     args.source_review, args.additional_dataset)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
