"""Hash-bound SFT preparation for the native STAC_BOT tokenizer and Transformer."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from biodiversity_ai.llm.training_data import file_hash


PROMPT_VERSION = "stac-evidence-history-v1"
SYSTEM = "Chỉ trả lời từ bằng chứng hiện tại; thiếu thì nói rõ. Dẫn nguồn [1], [2]."
REFUSAL = "Không đủ thông tin trong bằng chứng được cung cấp để trả lời."
NOISE = re.compile(r"\ufffd|quang cao|quảng cáo|\bfooter\b|đăng nhập|cookie", re.I)
CITATION = re.compile(r"\[(\d+)\]")
FOLLOWUPS = {
    "species_distribution": "Nó phân bố ở đâu?",
    "species_identification": "Đặc điểm nhận dạng của nó là gì?",
    "species_conservation": "Tình trạng bảo tồn của loài này thế nào?",
    "species_value": "Loài này có giá trị sử dụng gì?",
}


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"Expected object: {path}:{number}")
                yield row


def entities(row):
    return set(row.get("entity_ids", []))


def render_prompt(row):
    history = "".join(
        f"{'Người dùng' if turn['role'] == 'user' else 'Trợ lý'}: {turn['content']}\n"
        for turn in row.get("history", [])
    )
    evidence = "\n\n".join(
        f"[{item['number']}] {item['title']}\n{item['content']}"
        for item in row.get("evidence", [])
    )
    policy = row.get("prompt_policy")
    if policy not in (None, "value-source-v1"):
        raise ValueError("Unknown source prompt policy")
    system = SYSTEM if policy is None else (
        "Chỉ dùng bằng chứng hiện tại. History chỉ xác định loài và ý hỏi; nguồn mới thay nguồn cũ. "
        "Trả lời ngắn, đúng loài và ý hỏi; giữ nguyên số liệu, đơn vị, phủ định. "
        "Mỗi ý có dẫn nguồn [n] đúng đoạn hỗ trợ. Không tự tạo URL, không lặp. "
        "Chỉ từ chối khi thiếu bằng chứng phù hợp.")
    return (f"{system}\n{history}Người dùng: {row['question']}\n"
            f"Bằng chứng hiện tại:\n{evidence}\nTrợ lý:")


def encode_example(row, tokenizer, context):
    eos = tokenizer.token_to_id("<eos>")
    if eos is None:
        raise ValueError("Tokenizer must contain <eos>")
    prefix = tokenizer.encode(render_prompt(row), add_special_tokens=False).ids
    answer = tokenizer.encode(" " + row["approved_answer"].strip(),
                              add_special_tokens=False).ids + [eos]
    sequence = prefix + answer
    if not prefix or len(sequence) - 1 > context:
        return None
    # StacTransformer does not shift labels internally. Shift exactly once here.
    labels = [-100] * len(prefix) + answer
    return {"input_ids": sequence[:-1], "labels": labels[1:]}


def screening_reasons(row):
    reasons = []
    if row.get("approved") is not True or not row.get("approved_answer", "").strip():
        reasons.append("unapproved_or_empty")
    if not entities(row):
        reasons.append("missing_entity_ids")
    if not isinstance(row.get("question"), str) or not row["question"].strip():
        reasons.append("missing_question")
    evidence = row.get("evidence", [])
    numbers = [str(e["number"]) for e in evidence]
    if len(set(numbers)) != len(numbers) or any(not n.isdigit() or int(n) < 1 for n in numbers):
        reasons.append("invalid_evidence_numbers")
    answer = row.get("approved_answer", "")
    cites = set(CITATION.findall(answer))
    if cites - set(numbers):
        reasons.append("invalid_citation")
    if not row.get("should_abstain") and (not evidence or not cites):
        reasons.append("missing_evidence_or_citation")
    if any(NOISE.search(text) for text in [answer, *(e["content"] for e in evidence)]):
        reasons.append("noise_requires_review")
    for item in evidence:
        if not (item.get("source_url") or item.get("source_name")):
            reasons.append("missing_provenance")
        known = set(item.get("entity_ids", []))
        if item.get("entity_id"):
            known.add(item["entity_id"])
        if known and not known & entities(row) and not row.get("should_abstain"):
            reasons.append("wrong_entity_evidence")
    return sorted(set(reasons))


def prepare(train_path, validation_path, tokenizer_path, output, context=512, grounded_only=False):
    from tokenizers import Tokenizer

    if output.exists():
        raise FileExistsError(output)
    if context < 2:
        raise ValueError("Context must be at least two tokens")
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    raw = {"train": list(read_jsonl(train_path)), "validation": list(read_jsonl(validation_path))}
    train_entities = set().union(*(entities(r) for r in raw["train"]))
    val_entities = set().union(*(entities(r) for r in raw["validation"]))
    if train_entities & val_entities:
        raise ValueError("Train/validation entity overlap; do not repartition evaluated data")
    ids = [r["example_id"] for rows in raw.values() for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate example_id across SFT inputs")
    text_keys = lambda rows: {" ".join(r["question"].casefold().split()) for r in rows}
    if text_keys(raw["train"]) & text_keys(raw["validation"]):
        raise ValueError("Exact normalized questions overlap train/validation")
    prepared, queue, counts = {}, [], Counter()
    for part, rows in raw.items():
        accepted = []
        for row in rows:
            if row.get("partition", part) != part:
                raise ValueError(f"Wrong partition: {row['example_id']}")
            reasons = screening_reasons(row)
            if grounded_only and part == "train" and not row.get("should_abstain"):
                from biodiversity_ai.llm.evidence_policy import lexical_support
                if not lexical_support(row.get("approved_answer", ""), row.get("evidence", [])):
                    reasons.append("answer_not_lexically_supported_requires_review")
                from biodiversity_ai.llm.evidence_policy import evidence_name
                from biodiversity_ai.assistant.entity_matching import mentions
                if not row.get("history") and not any(
                        mentions(row["question"], evidence_name(e)) for e in row.get("evidence", [])):
                    reasons.append("question_source_entity_name_requires_review")
            if reasons:
                queue.append({"partition": part, "example_id": row["example_id"],
                              "reasons": reasons, "row": row})
                counts.update(f"{part}:excluded:{r}" for r in reasons)
            else:
                accepted.append({**row, "kind": "single", "history": row.get("history", [])})
        groups = defaultdict(list)
        for row in accepted:
            if len(entities(row)) == 1 and not row.get("should_abstain"):
                groups[next(iter(entities(row)))].append(row)
        augmented = list(accepted)
        if part == "train" and not grounded_only:
            for row in accepted:
                if row.get("should_abstain"):
                    continue
                claim = " ".join(CITATION.sub("", row["approved_answer"]).split()).casefold()
                supporting = next((e for e in row["evidence"]
                                   if claim and claim in " ".join(e["content"].split()).casefold()
                                   and set(CITATION.findall(row["approved_answer"])) <= {str(e["number"])}), None)
                if supporting:
                    augmented.append({**row, "example_id": row["example_id"] + ":extractive",
                                      "question": row["question"] + " Trích thông tin liên quan từ nguồn.",
                                      "evidence": [supporting], "kind": "extractive_reading"})
        for members in groups.values():
            for row in members:
                previous = next((r for r in members if r.get("intent") != row.get("intent")), None)
                followup = FOLLOWUPS.get(row.get("intent"))
                if previous is not None and followup:
                    augmented.append({**row, "example_id": row["example_id"] + ":followup",
                                      "question": followup, "kind": "followup",
                                      "history": [{"role": "user", "content": previous["question"]},
                                                  {"role": "assistant", "content": previous["approved_answer"]}]})
        # Negatives stay in train and are identified as synthetic, not expert approvals.
        if part == "train":
            positives = [r for r in accepted if not r.get("should_abstain")]
            for index, row in enumerate(positives):
                if index % 10:
                    continue
                donor = next((r for r in positives if not entities(r) & entities(row)), None)
                if donor:
                    augmented.append({**row, "example_id": row["example_id"] + ":entity_switch",
                                      "kind": "entity_switch",
                                      "history": [{"role": "user", "content": donor["question"]},
                                                  {"role": "assistant", "content": donor["approved_answer"]}]})
                for kind, evidence in [("no_evidence", []),
                                       ("wrong_entity", donor["evidence"] if donor else None)]:
                    if evidence is None:
                        continue
                    augmented.append({**row, "example_id": row["example_id"] + ":" + kind,
                                      "kind": kind, "history": [], "evidence": evidence,
                                      "approved_answer": REFUSAL, "should_abstain": True,
                                      "synthetic": True, "approval_basis": "synthetic_evidence_ablation",
                                      "human_reviewed": False})
        prepared[part] = []
        for row in augmented:
            encoded = encode_example(row, tokenizer, context)
            if encoded is None:
                queue.append({"partition": part, "example_id": row["example_id"],
                              "reasons": ["exceeds_context_no_truncation"], "row": row})
                counts[f"{part}:excluded_long:{row['kind']}"] += 1
                continue
            prepared[part].append({**row, **encoded})
            counts[f"{part}:{row['kind']}"] += 1
    output.mkdir(parents=True)
    for name, rows in [*prepared.items(), ("review-queue", queue)]:
        with (output / f"{name}.jsonl").open("x", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    report = {"status": "ready_for_training" if all(prepared.values()) else "blocked_empty_partition",
              "training_policy": "lexically_supported_v2" if grounded_only else "original_v1",
              "prompt_version": PROMPT_VERSION, "context_length": context,
              "tokenizer_sha256": file_hash(tokenizer_path),
              "inputs": {"train": file_hash(train_path), "validation": file_hash(validation_path)},
              "output_sha256": {p: file_hash(output / f"{p}.jsonl") for p in prepared},
              "counts": dict(counts), "review_queue_rows": len(queue), "test_used": False,
              "limitations": ["Screening is not scientific or intent-label approval.",
                              "Unknown evidence entity identity cannot be verified automatically.",
                              "Synthetic negatives do not prove learned refusal."]}
    (output / "manifest.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--context-length", type=int, default=512)
    parser.add_argument("--grounded-only", action="store_true",
                        help="Quarantine train answers without lexical source support; preserve validation policy")
    args = parser.parse_args()
    print(json.dumps(prepare(args.train, args.validation, args.tokenizer,
                             args.output_directory, args.context_length, args.grounded_only), indent=2))


if __name__ == "__main__":
    main()
