"""Read-only data/tokenizer audit; never imports torch or loads a checkpoint."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tokenizers import Tokenizer
from biodiversity_ai.llm.instruction_data import encode_example, read_jsonl, render_prompt
from biodiversity_ai.llm.source_context import input_view
from biodiversity_ai.llm.grounded_sources import source_response
from biodiversity_ai.llm.training_data import file_hash


def audit(root):
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    result = {"model_loaded": False, "tokenizer_sha256": file_hash(root / "tokenizer.json"), "partitions": {}}
    for part in ("train_probe", "train", "replay_train", "development", "confirmation"):
        groups, counts = defaultdict(list), Counter()
        lengths, blocked = [], []
        for row in read_jsonl(root / f"data/{part}.jsonl"):
            view = input_view(row)
            prompt = render_prompt(view)
            target = row["approved_answer"].strip()
            prefix = tokenizer.encode(prompt, add_special_tokens=False).ids
            answer = tokenizer.encode(" " + target, add_special_tokens=False).ids
            item = encode_example({**view, "approved_answer": target}, tokenizer, 512)
            counts["rows"] += 1
            counts["refusals"] += row["expected_refusal"]
            counts["overflow"] += item is None
            counts["roundtrip_mismatch"] += tokenizer.decode(answer, skip_special_tokens=False).strip() != target
            counts["joint_encoding_differs"] += tokenizer.encode(prompt + " " + target, add_special_tokens=False).ids != prefix + answer
            if item:
                start = len(prefix) - 1
                counts["shift_or_mask_error"] += not (
                    item["labels"][:start] == [-100] * start
                    and item["labels"][start:] == answer + [tokenizer.token_to_id("<eos>")]
                    and item["input_ids"] == prefix + answer)
            if not row["expected_refusal"] and not row.get("synthetic"):
                counts["gold_blocked_without_question"] += not source_response(target, view["evidence"])["accepted"]
                delivery = source_response(target, view["evidence"], view["question"], view.get("history", []))
                counts["gold_blocked_with_question"] += not delivery["accepted"]
                if not delivery["accepted"]:
                    blocked.append({"id": row["example_id"], "question": view["question"], "history": view.get("history", []),
                                    "answer": target, "evidence": view["evidence"], "reason": delivery["reason"]})
            groups[prompt].append((row["example_id"], target))
            lengths.append((len(prefix), len(answer) + 1))
        conflicts = [values for values in groups.values() if len({v[1] for v in values}) > 1]
        result["partitions"][part] = {**counts, "conflicting_prompt_count": len(conflicts),
            "conflicts": conflicts[:5], "blocked_gold": blocked, "prompt_tokens_mean": sum(p for p, _ in lengths) / len(lengths),
            "target_tokens_mean": sum(t for _, t in lengths) / len(lengths),
            "target_tokens_max": max(t for _, t in lengths)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.bundle)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "model_loaded": False, "rows": {
        p: r["rows"] for p, r in result["partitions"].items()}}, ensure_ascii=True))
