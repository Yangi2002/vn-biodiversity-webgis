"""Question-only source windows with original character spans; no answer-driven retrieval."""

from copy import deepcopy
import re

from biodiversity_ai.assistant.entity_matching import normalize, mentions
from biodiversity_ai.llm.grounded_sources import snapshot_hash
from biodiversity_ai.llm.evidence_policy import resolve_from_names
from biodiversity_ai.llm.instruction_data import CITATION, encode_example, render_prompt

BOILERPLATE = re.compile(
    r"web\s*admin|documentation\s+and\s+reference\s+sources|tin\s+mới\s+cập\s+nhật|"
    r"vòng\s+tròn\s+khép\s+kín|đăng\s*nhập|quảng\s*cáo|\bcookie\b|\bfooter\b", re.I)


def input_view(row):
    return row.get("model_input", row)


def encode_source_example(row, tokenizer, context):
    return encode_example({**input_view(row), "approved_answer": row["approved_answer"]}, tokenizer, context)


def reference_quality_reasons(row):
    if row.get("should_abstain"):
        return []
    return ["reference_contains_website_boilerplate"] if BOILERPLATE.search(row.get("approved_answer", "")) else []


def clean_spans(content, tokenizer, limit=96):
    """Return contiguous, non-noise source spans, never a rewritten biological claim."""
    spans = []
    for paragraph in re.finditer(r"[^\n]+", content):
        start, end = paragraph.span()
        if BOILERPLATE.search(paragraph.group()):
            continue
        # Sentence boundaries preserve decimals and keep negation with the claim.
        boundaries = [start, *[start + m.end() for m in re.finditer(r"[.!?](?=\s+[A-ZÀ-Ỹ]|$)", paragraph.group())], end]
        boundaries = sorted(set(boundaries))
        for left, right in zip(boundaries, boundaries[1:]):
            while left < right and content[left].isspace():
                left += 1
            if left == right:
                continue
            whole = len(tokenizer.encode(content[left:right], add_special_tokens=False).ids) <= limit
            cursor = left
            while cursor < right:
                low, high = cursor, right
                while low < high:
                    middle = (low + high + 1) // 2
                    if len(tokenizer.encode(content[cursor:middle], add_special_tokens=False).ids) <= limit:
                        low = middle
                    else:
                        high = middle - 1
                stop = low
                if stop <= cursor:
                    break
                if stop < right:
                    space = content.rfind(" ", cursor, stop)
                    if space > cursor:
                        stop = space
                spans.append({"start": cursor, "end": stop, "partial_sentence": not whole})
                cursor = stop
                while cursor < right and content[cursor].isspace():
                    cursor += 1
    merged = []
    for index, span in enumerate(spans):
        if span["partial_sentence"]:
            continue
        stop = span["end"]
        for other in spans[index + 1:]:
            if (other["partial_sentence"] or content[stop:other["start"]].strip()
                    or len(tokenizer.encode(content[span["start"]:other["end"]], add_special_tokens=False).ids) > limit):
                break
            stop = other["end"]
            merged.append({"start": span["start"], "end": stop, "partial_sentence": False})
    return [*spans, *merged]


def compact_history(row):
    history = row.get("history", [])
    users = [i for i, t in enumerate(history) if t["role"] == "user"]
    keep = set(users[-2:])
    names = {e["title"].rsplit(" - ", 1)[0] for e in row.get("evidence", [])}
    anchor = next((i for i in reversed(users) if any(mentions(history[i]["content"], n) for n in names)), None)
    if anchor is not None:
        keep.add(anchor)
    selected, actions = [], []
    for i, turn in enumerate(history):
        if turn["role"] == "user" and i in keep:
            selected.append(deepcopy(turn))
        elif turn["role"] == "assistant" and i - 1 in keep:
            if len(turn["content"]) <= 160:
                selected.append(deepcopy(turn))
            else:
                selected.append({"role": "assistant", "content": "[Trả lời cũ rút gọn; dùng bằng chứng hiện tại.]"})
                actions.append({"turn": i, "action": "compact_old_assistant", "sha256": snapshot_hash(turn["content"])})
        else:
            actions.append({"turn": i, "action": "omit_old_turn", "sha256": snapshot_hash(turn["content"])})
    return selected, actions


def pack_context(row, tokenizer, context=512, answer_budget=192, chunk_cache=None):
    """Selection sees query/history/source only, never approved/expected answers or entity labels."""
    if not 0 < answer_budget < context:
        raise ValueError("Answer budget must leave prompt room")
    history, actions = compact_history(row)
    current = {"question": row["question"], "history": history, "evidence": []}
    if row.get("prompt_policy") is not None:
        current["prompt_policy"] = row["prompt_policy"]
    query_words = set(re.findall(r"\w+", normalize(row["question"] + " " + " ".join(
        t["content"] for t in history if t["role"] == "user"))))
    rejected = []
    # Give each source its own share before considering long paragraphs.
    share = max(16, (context - answer_budget - len(tokenizer.encode(render_prompt(current), add_special_tokens=False).ids))
                // max(1, len(row.get("evidence", []))) - 20)
    sources = row.get("evidence", [])
    names = [(e["title"].rsplit(" - ", 1)[0], e["document_id"]) for e in sources]
    resolved = resolve_from_names(row["question"], history, names)
    preferred = set(resolved) if len(resolved) == 1 else set()
    ordered = sorted(sources, key=lambda e: e["document_id"] not in preferred)
    for source in ordered:
        allowance = share
        if source["document_id"] in preferred:
            allowance = max(share, context - answer_budget - len(tokenizer.encode(render_prompt(current), add_special_tokens=False).ids)
                            - 60 * (len(sources) - 1) - 25)
        elif preferred:
            allowance = min(48, share)
        chunk_limit = max(8, min(256, allowance))
        if chunk_cache is None:
            spans = clean_spans(source["content"], tokenizer, chunk_limit)
        else:
            key = (source["content"], chunk_limit)
            if key not in chunk_cache:
                chunk_cache[key] = clean_spans(source["content"], tokenizer, chunk_limit)
            spans = list(chunk_cache[key])
        def rank(span):
            text = source["content"][span["start"]:span["end"]]
            words = set(re.findall(r"\w+", normalize(text)))
            header = normalize(text) == normalize(source["content"].split("\n", 1)[0])
            return (not header, len(words & query_words), -span["start"], span["end"] - span["start"])
        spans.sort(key=rank, reverse=True)
        chosen = None
        for span in spans:
            item = {**deepcopy(source), "content": source["content"][span["start"]:span["end"]],
                    "source_char_span": [span["start"], span["end"]],
                    "source_content_sha256": snapshot_hash(source["content"]),
                    "partial_sentence": span["partial_sentence"]}
            attempt = {**current, "evidence": [*current["evidence"], item]}
            if len(tokenizer.encode(render_prompt(attempt), add_special_tokens=False).ids) + answer_budget <= context:
                chosen = item
                break
        if chosen is None:
            rejected.append({"document_id": source["document_id"], "reason": "no_clean_chunk_fits"})
        else:
            current["evidence"].append(chosen)
    overflow = len(tokenizer.encode(render_prompt(current), add_special_tokens=False).ids) + answer_budget > context
    original_order = {str(e["number"]): i for i, e in enumerate(sources)}
    current["evidence"].sort(key=lambda e: original_order[str(e["number"])])
    # A dropped source is reported, not silently relabeled as a correct no-evidence case.
    reference_audit = {}
    if isinstance(row.get("approved_answer"), str):
        target_tokens = len(tokenizer.encode(" " + row["approved_answer"], add_special_tokens=False).ids) + 1
        prompt_tokens = len(tokenizer.encode(render_prompt(current), add_special_tokens=False).ids)
        reference_audit = {"evaluation_only": True, "target_tokens": target_tokens,
            "fits_generation_budget": target_tokens <= answer_budget and prompt_tokens + target_tokens <= context}
    return {**row, "model_input": current, "reference_audit": reference_audit,
            "context_audit": {"selection": "question_history_only", "gold_used_for_selection": False,
                "context_length": context, "answer_budget": answer_budget, "history_actions": actions,
                "rejected_sources": rejected, "overflow": overflow,
                "all_sources_retained": len(current["evidence"]) == len(row.get("evidence", []))}}


def first_extractive_sentence(row):
    """Auxiliary TRAIN task; original full-answer labels remain untouched."""
    answer = CITATION.sub("", row["approved_answer"]).strip()
    first = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ỹ])", answer, maxsplit=1)[0]
    citations = CITATION.findall(row["approved_answer"])
    if (len(first.split()) < 3 or not citations or BOILERPLATE.search(first)
            or re.search(r"\b(?:sp|spp|subsp|var|Dr|TS|ThS|GS)\.$", first)):
        return None
    return first + " [" + citations[0] + "]"
