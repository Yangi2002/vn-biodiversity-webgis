"""Short TRAIN-ONLY extraction exercises and answer-token importance weights."""

import random
import re

from biodiversity_ai.llm.evidence_curriculum_data import question, summarize
from biodiversity_ai.llm.instruction_data import REFUSAL, encode_example, render_prompt

VERSION = "value-focus-v1"


def has_pair_gain(predictions, baseline):
    """A fixed lucky value is insufficient: both changed-evidence cases must pass."""
    return summarize(predictions)["pairs_passed"] > summarize(baseline)["pairs_passed"]


# Linguistic strings for fictitious exercises, not occurrence claims or current
# administrative classifications. Generation never reads evaluation answers.
PLACES = ("Hà Nội", "Huế", "Cà Mau", "Đà Lạt", "Nha Trang", "Sơn La", "Tây Ninh", "Sóc Trăng",
          "Hải Phòng", "Quảng Ninh", "Vĩnh Long", "Kon Tum", "Gia Lai", "Đồng Tháp", "Lạng Sơn",
          "Bắc Kạn", "Yên Bái", "Bình Thuận", "An Giang", "Quảng Bình", "Ninh Thuận", "Cần Thơ")


def short_train_examples(groups=64, seed=3407):
    if groups < 1:
        raise ValueError("Positive value group count required")
    rng = random.Random(seed + 70129)
    rows = []
    for group in range(groups):
        name = f"Loài tập đọc giá trị {group:04d}"
        numbers = rng.sample(range(1, 1000), 4)
        places = rng.sample(PLACES, 4)

        def source(section, value, number, other=False):
            source_name = name + (" Đối chứng" if other else "")
            claim = f"Vỏ dài {value} mm." if section == "identification" else f"Ghi nhận tại {value}."
            return {"number": number, "document_id": f"value:{group}:{section}:{value}:{other}",
                    "entity_id": f"value:{group}:{other}", "title": f"{source_name} - {section}",
                    "content": f"{source_name}\n{claim}", "source_name": "self_authored_value_exercise",
                    "source_url": f"urn:stac-bot:value-exercise:{group}:{section}:{number}:{other}", "synthetic": True}

        def add(section, value, kind, sources, pair=None, history=None, refuse=False):
            target = next((e for e in sources if e["entity_id"] == f"value:{group}:False"
                           and e["title"].endswith(" - " + section)), None)
            claim = f"Vỏ dài {value} mm." if section == "identification" else f"Ghi nhận tại {value}."
            answer = REFUSAL if refuse else f"{claim} [{target['number']}]"
            rows.append({"example_id": f"value-focus:train:{group}:{len(rows)}", "partition": "train",
                         "group_id": f"value:train:{group:04d}", "question": question(name, section, group),
                         "history": history or [], "evidence": sources, "entity_ids": [f"value:{group}:False"],
                         "approved": True, "approved_answer": answer, "expected_answer": answer,
                         "required_spans": [] if refuse else [f"{value} mm" if section == "identification" else value],
                         "forbidden_spans": [], "required_citations": [] if refuse else [str(target["number"])],
                         "expected_refusal": refuse, "should_abstain": refuse, "pair_id": pair,
                         "kind": kind, "section": section, "synthetic": True, "training_permitted": True,
                         "human_scientific_review": False, "training_origin": VERSION, "fixture_version": VERSION})

        for section, values in (("identification", numbers[:2]), ("distribution", places[:2])):
            for value in values:
                add(section, value, "direct", [source(section, value, 1)], pair=f"value:train:{group}:{section}")
        # Correct source position changes within each fact-change pair.
        section = "identification" if group % 2 == 0 else "distribution"
        values = numbers[2:] if section == "identification" else places[2:]
        start_position = rng.randrange(3)
        for variant, value in enumerate(values):
            target = source(section, value, 1)
            wrong_value = numbers[0] if section == "identification" else places[0]
            wrong_section = "distribution" if section == "identification" else "identification"
            wrong_section_value = places[0] if section == "identification" else numbers[0]
            sources = [source(section, wrong_value, 1, True), source(wrong_section, wrong_section_value, 2)]
            rng.shuffle(sources)
            sources.insert((start_position + variant) % 3, target)
            for number, item in enumerate(sources, 1):
                item["number"] = number
            add(section, value, "distractor", sources, pair=f"value:train:{group}:citation")
        section = "identification" if group % 2 == 0 else "distribution"
        old_value, new_value = (numbers[0], numbers[1]) if section == "identification" else (places[0], places[1])
        old_claim = f"Vỏ dài {old_value} mm." if section == "identification" else f"Ghi nhận tại {old_value}."
        history = [{"role": "user", "content": question(name, section, 0)},
                   {"role": "assistant", "content": old_claim + " [1]"}]
        add(section, new_value, "updated_evidence", [source(section, new_value, 1)], history=history)
        add("distribution", places[0], "no_evidence", [], refuse=True)
    return rows


def encode_focused(row, tokenizer, context, value_weight=4.0, citation_weight=2.0):
    """Align character offsets on the SAME answer encoding used by encode_example.

    The model consumes x[t] and predicts labels[t]; offset j in the answer maps
    to label position len(prompt)-1+j. Prompt and right-padding weights stay zero.
    """
    if value_weight < 1 or citation_weight < 1:
        raise ValueError("Importance weights must be >= 1")
    encoded = encode_example(row, tokenizer, context)
    if encoded is None:
        raise ValueError(f"Over-context focused row: {row['example_id']}")
    prefix_size = len(tokenizer.encode(render_prompt(row), add_special_tokens=False).ids)
    answer = " " + row["approved_answer"].strip()
    tokens = tokenizer.encode(answer, add_special_tokens=False)
    if len(tokens.ids) != len(tokens.offsets):
        raise ValueError("Tokenizer must expose answer token offsets")
    start = prefix_size - 1
    if encoded["labels"][start:-1] != tokens.ids:
        raise ValueError("Answer importance weights do not match shifted labels")
    weights = [0.0 if label == -100 else 1.0 for label in encoded["labels"]]
    spans = []
    for value in ([] if row["expected_refusal"] else row["required_spans"]):
        matches = list(re.finditer(r"(?<!\w)" + re.escape(value) + r"(?!\w)", answer, flags=re.IGNORECASE))
        if not matches:
            raise ValueError(f"Required fact absent from authored target: {row['example_id']}")
        spans += [(m.start(), m.end(), value_weight) for m in matches]
    spans += [(m.start(), m.end(), citation_weight) for m in re.finditer(r"\[\d+\]", answer)]
    for begin, end, importance in spans:
        matched = False
        for j, (left, right) in enumerate(tokens.offsets):
            if not 0 <= left <= right <= len(answer):
                raise ValueError("Unexpected tokenizer offset coordinate system")
            if right > left and left < end and right > begin:
                weights[start + j] = max(weights[start + j], importance)
                matched = True
        if not matched:
            raise ValueError("Focus span did not align to any supervised answer token")
    if weights[-1] != 1.0:
        raise ValueError("EOS must remain supervised with ordinary weight")
    return {**row, **encoded, "loss_weights": weights}


def batch_weights(rows, labels):
    import torch
    result = torch.zeros(labels.shape, dtype=torch.float32, device=labels.device)
    for index, row in enumerate(rows):
        values = row["loss_weights"]
        if len(values) != len(row["labels"]) or len(values) > labels.shape[1]:
            raise ValueError("Focused weights/labels length mismatch")
        result[index, :len(values)] = torch.tensor(values, dtype=torch.float32, device=labels.device)
    if (result[labels == -100] != 0).any() or (result[labels != -100] < 1).any():
        raise ValueError("Prompt/padding must have zero weight; targets must remain supervised")
    return result


def focused_loss(logits, labels, weights, per_example=False):
    import torch.nn.functional as F
    if weights.shape != labels.shape or not weights.isfinite().all() or (weights < 0).any():
        raise ValueError("Invalid token importance weights")
    if (weights[labels == -100] != 0).any():
        raise ValueError("Prompt/padding weights must be zero")
    if (weights[labels != -100] < 1).any():
        raise ValueError("All answer targets including EOS must remain supervised")
    losses = F.cross_entropy(logits.transpose(1, 2), labels, ignore_index=-100, reduction="none")
    denominators = weights.sum(dim=1)
    if (denominators <= 0).any():
        raise ValueError("Every row requires weighted targets")
    if per_example:
        return (losses * weights).sum(dim=1) / denominators
    return (losses * weights).sum() / denominators.sum()
