"""Owned synthetic reading curriculum. It does not assert facts about real species.

Train, development and assessment entities and fact pools are separate. The old
17 reading probes remain an exposed regression set and never enter training.
"""

from collections import Counter
import random

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.evidence_reading import reading_cases, score_reading_answer
from biodiversity_ai.llm.instruction_data import REFUSAL, render_prompt
from biodiversity_ai.llm.small_learning_data import PROTECTED_DEVELOPMENT_SHA256
from biodiversity_ai.llm.training_data import records_hash

VERSION = "evidence-curriculum-v1"
FAMILIES = ("direct", "distractor", "followup", "history_switch", "explicit_switch",
            "updated_evidence", "no_evidence", "wrong_entity", "wrong_section", "ambiguous")
SECTIONS = ("identification", "distribution", "biology_ecology", "conservation", "value_and_use", "description")
POOLS = {
    "train": {"label": "Tập học", "size_start": 10, "locations": ("Quảng Bình", "Ninh Thuận", "Cần Thơ", "Lào Cai", "Bến Tre", "Phú Yên"),
              "activity": ("sáng sớm", "chiều tối", "nửa đêm", "giữa trưa"), "status": ("LC", "NT", "DD"),
              "use": ("Quan sát tập tính", "Theo dõi sự phát triển", "Nghiên cứu cấu trúc", "Làm mẫu thực hành"),
              "colors": ("xanh nhạt", "nâu sẫm", "vàng nhạt", "trắng ngà")},
    "validation": {"label": "Kiểm định", "size_start": 310, "locations": ("Bắc Kạn", "Bình Định", "Đắk Nông"),
                   "activity": ("chập choạng", "sau hoàng hôn"), "status": ("EN", "VU"),
                   "use": ("Khảo sát cấu trúc sinh cảnh", "Nghiên cứu lớp vỏ"), "colors": ("đỏ nhạt", "xám bạc")},
    "assessment": {"label": "Xác nhận", "size_start": 610, "locations": ("Yên Bái", "Bình Thuận", "An Giang"),
                   "activity": ("trước bình minh", "đầu buổi sáng"), "status": ("CR", "NE"),
                   "use": ("Ghi nhận phản ứng ánh sáng", "Khảo sát chu kỳ phát triển"), "colors": ("tím nhạt", "đen bóng")},
}


def species(partition, group, suffix=""):
    return f"Loài mô phỏng {POOLS[partition]['label']} {group:04d}{suffix}"


def question(name, section, style):
    variants = {
        "identification": (f"{name} có đặc điểm nhận dạng như thế nào?", f"Đặc điểm nhận dạng của {name} là gì?", f"Hãy nêu đặc điểm nhận dạng của {name}.", f"Cho biết đặc điểm nhận dạng của {name}."),
        "distribution": (f"{name} phân bố ở đâu?", f"Phân bố của {name} được ghi nhận ở đâu?", f"Cho biết nơi phân bố của {name}.", f"{name} được ghi nhận phân bố ở đâu?"),
        "biology_ecology": (f"Sinh học và sinh thái của {name} có gì đáng chú ý?", f"Hãy nêu sinh học và sinh thái của {name}.", f"Cho biết sinh thái của {name}.", f"Về sinh học và sinh thái, {name} hoạt động ra sao?"),
        "conservation": (f"Tình trạng và biện pháp bảo tồn {name} là gì?", f"Tình trạng bảo tồn của {name} thế nào?", f"Cho biết tình trạng bảo tồn và biện pháp bảo vệ {name}.", f"Hãy nêu thông tin bảo tồn của {name}."),
        "value_and_use": (f"{name} có giá trị hoặc công dụng gì?", f"Giá trị sử dụng của {name} là gì?", f"Cho biết công dụng của {name}.", f"Hãy nêu giá trị của {name}."),
        "description": (f"Hãy mô tả tổng quan về {name}.", f"Mô tả tổng quan của {name} là gì?", f"Cho biết mô tả của {name}.", f"Hãy nêu thông tin tổng quan về {name}."),
    }
    return variants[section][style % 4]


def fact(partition, group, section, variant):
    pool = POOLS[partition]
    size = pool["size_start"] + ((group * 11 + variant * 37) % 280)
    pick = lambda key: pool[key][(group + variant) % len(pool[key])]
    if section == "identification":
        return f"Vỏ dài {size} mm.", [f"{size} mm"]
    if section == "distribution":
        place = pick("locations")
        return f"Ghi nhận tại {place}.", [place]
    if section == "biology_ecology":
        time = pick("activity")
        return f"Hoạt động chủ yếu lúc {time}.", [time]
    if section == "conservation":
        status = pick("status")
        return f"Tình trạng: {status}. Biện pháp: Giữ nơi sinh sản.", [status, "Giữ nơi sinh sản"]
    if section == "value_and_use":
        use = pick("use")
        return f"{use}.", [use]
    # Keep the color fixed within a pair, so negation (not color identity) is
    # what distinguishes the positive and negative evidence.
    color = pool["colors"][group % len(pool["colors"])]
    claim = f"Có vỏ màu {color}." if variant == 0 else f"Không có vỏ màu {color}."
    return claim, [claim.rstrip(".")]


def evidence(partition, group, section, variant, number, suffix=""):
    name = species(partition, group, suffix)
    claim, _ = fact(partition, group, section, variant)
    return {"number": number, "document_id": f"synthetic:{partition}:{group}:{suffix}:{section}:{variant}",
            "entity_id": f"synthetic:{partition}:{group}:{suffix}", "title": f"{name} - {section}",
            "content": f"{name}\n{claim}", "source_name": "self_authored_synthetic_curriculum",
            "source_url": f"urn:stac-bot:synthetic:{partition}:{group}:{section}:{variant}:{suffix}",
            "synthetic": True}


def make_partition(partition, groups, seed=3407):
    if partition not in POOLS or groups < 1:
        raise ValueError("Unknown partition or non-positive group count")
    rng = random.Random(seed + {"train": 0, "validation": 100000, "assessment": 200000}[partition])
    rows = []
    for group in range(groups):
        name = species(partition, group)

        def add(family, section, variant, sources, query=None, history=None, refuse=False, pair=None):
            target = next((e for e in sources if e["entity_id"] == f"synthetic:{partition}:{group}:"
                           and e["title"].endswith(" - " + section)), None)
            claim, spans = fact(partition, group, section, variant)
            answer = REFUSAL if refuse else f"{claim} [{target['number']}]"
            rows.append({"example_id": f"curriculum:{partition}:{group}:{len(rows)}", "partition": partition,
                         "group_id": f"{partition}:{group:04d}",
                         "question": query or question(name, section, rng.randrange(4)), "history": history or [],
                         "evidence": sources, "entity_ids": [f"synthetic:{partition}:{group}:"],
                         "approved": True, "approved_answer": answer, "expected_answer": answer,
                         "required_spans": [] if refuse else spans, "forbidden_spans": [],
                         "required_citations": [] if refuse else [str(target["number"])],
                         "expected_refusal": refuse, "should_abstain": refuse,
                         "pair_id": pair, "kind": family, "section": section,
                         "synthetic": True, "training_permitted": partition == "train",
                         "human_scientific_review": False, "fixture_version": VERSION})
            if not refuse and section == "description":
                rows[-1]["exact_claim"] = claim.rstrip(".")

        # Same entity and question, changed fact and sometimes changed citation:
        # a fixed entity->answer lookup cannot solve both variants.
        for index, section in enumerate(SECTIONS):
            shared_question = question(name, section, group + index)
            family = "direct" if (group + index) % 2 == 0 else "distractor"
            for variant in (0, 1):
                target = evidence(partition, group, section, variant, 1)
                sources = [target]
                if family == "distractor":
                    sources += [evidence(partition, group + 1, section, 1 - variant, 2, " Đối chứng"),
                                evidence(partition, group, SECTIONS[(index + 1) % len(SECTIONS)], variant, 3)]
                    rng.shuffle(sources)
                    for number, source in enumerate(sources, 1):
                        source["number"] = number
                add(family, section, variant, sources, shared_question,
                    pair=f"{partition}:{group}:{section}")

        # Follow-up with the same entity and with a later explicit entity switch.
        for section, pronoun in [("distribution", "Nó phân bố ở đâu?"),
                                  ("identification", "Đặc điểm nhận dạng của nó là gì?")]:
            history = [{"role": "user", "content": question(name, "description", 0)},
                       {"role": "assistant", "content": fact(partition, group, "description", 0)[0] + " [1]"}]
            add("followup", section, 1, [evidence(partition, group, section, 1, 1)], pronoun, history)
            older = species(partition, group + 1, " Trước")
            history = [{"role": "user", "content": question(older, "description", 0)},
                       {"role": "assistant", "content": fact(partition, group + 1, "description", 0)[0] + " [1]"},
                       {"role": "user", "content": f"Chuyển sang {name}, hãy mô tả tổng quan."},
                       {"role": "assistant", "content": fact(partition, group, "description", 0)[0] + " [1]"}]
            add("history_switch", section, 0, [evidence(partition, group, section, 0, 2),
                                              evidence(partition, group + 1, section, 1, 1, " Trước")], pronoun, history)

        older = species(partition, group + 1, " Trước")
        for section in ("distribution", "value_and_use"):
            history = [{"role": "user", "content": question(older, section, 0)},
                       {"role": "assistant", "content": fact(partition, group + 1, section, 0)[0] + " [1]"}]
            add("explicit_switch", section, 1, [evidence(partition, group + 1, section, 0, 1, " Trước"),
                                               evidence(partition, group, section, 1, 2)],
                question(name, section, 1), history)

        for section in ("identification", "distribution"):
            history = [{"role": "user", "content": question(name, section, 0)},
                       {"role": "assistant", "content": fact(partition, group, section, 0)[0] + " [1]"}]
            add("updated_evidence", section, 1, [evidence(partition, group, section, 1, 1)],
                question(name, section, 1), history)

        add("no_evidence", "distribution", 0, [], refuse=True)
        add("wrong_entity", "distribution", 0, [evidence(partition, group + 1, "distribution", 0, 1, " Khác")], refuse=True)
        add("wrong_section", "distribution", 0, [evidence(partition, group, "identification", 0, 1)], refuse=True)
        add("ambiguous", "distribution", 0, [evidence(partition, group, "distribution", 0, 1),
                                              evidence(partition, group + 1, "distribution", 0, 2, " Khác")],
            "Nó phân bố ở đâu?", refuse=True)
    return rows


def score_answer(row, answer):
    # Refusal plus appended invented facts is not accepted as a correct refusal.
    if row["expected_refusal"]:
        passed = normalize(answer).strip(" .!?") == normalize(REFUSAL).strip(" .!?")
        return {"task_pass": passed, "expected_refusal": True, "canonical_refusal": passed}
    return score_reading_answer(row, answer)


def summarize(rows):
    by_kind = {}
    for kind in FAMILIES:
        subset = [r for r in rows if r["kind"] == kind]
        by_kind[kind] = {"cases": len(subset), "passed": sum(r["score"]["task_pass"] for r in subset)}
    pairs = {}
    for row in rows:
        if row.get("pair_id"):
            pairs.setdefault(row["pair_id"], []).append(row["score"]["task_pass"])
    return {"cases": len(rows), "passed": sum(r["score"]["task_pass"] for r in rows),
            "by_kind": by_kind, "counterfactual_pairs": len(pairs),
            "pairs_passed": sum(len(v) == 2 and all(v) for v in pairs.values()),
            "synthetic_task_checks_only": True, "real_world_factuality_measured": False}


def validate_partitions(partitions):
    required = {"train", "validation", "assessment"}
    if set(partitions) != required:
        raise ValueError("Require train, validation and assessment partitions")
    snapshots, sets = {}, {}
    protected = reading_cases()
    if records_hash(protected) != PROTECTED_DEVELOPMENT_SHA256:
        raise ValueError("The exposed 17 regression probes were changed")
    protected_questions = {normalize(r["question"]) for r in protected}
    protected_names = {normalize(e["title"].rsplit(" - ", 1)[0]) for r in protected for e in r["evidence"]}
    for name, rows in partitions.items():
        if not rows or any(r["partition"] != name or r["training_permitted"] != (name == "train") for r in rows):
            raise ValueError(f"Invalid partition permissions: {name}")
        ids = {r["example_id"] for r in rows}
        if len(ids) != len(rows):
            raise ValueError("Duplicate example IDs")
        names = {normalize(e["title"].rsplit(" - ", 1)[0]) for r in rows for e in r["evidence"]}
        questions = {normalize(r["question"]) for r in rows if r["kind"] not in ("followup", "history_switch", "ambiguous")}
        prompts = {render_prompt(r) for r in rows}
        if len(prompts) != len(rows):
            raise ValueError(f"Duplicate complete prompts in {name}")
        if names & protected_names or questions & protected_questions:
            raise ValueError("Protected reading probes leaked into curriculum")
        if set(Counter(r["kind"] for r in rows)) != set(FAMILIES):
            raise ValueError("Missing a required conversation/evidence task family")
        for row in rows:
            if not score_answer(row, row["expected_answer"])["task_pass"]:
                raise ValueError(f"Authored target failed checks: {row['example_id']}")
        sets[name] = (ids, names, prompts, questions)
        snapshots[name] = {"rows": len(rows), "records_sha256": records_hash(rows),
                           "by_kind": dict(Counter(r["kind"] for r in rows))}
    for a, b in (("train", "validation"), ("train", "assessment"), ("validation", "assessment")):
        if any(x & y for x, y in zip(sets[a], sets[b])):
            raise ValueError(f"Cross-partition entity, prompt, question or ID overlap: {a}/{b}")
    return {"version": VERSION, "partitions": snapshots,
            "protected_regression_sha256": PROTECTED_DEVELOPMENT_SHA256,
            "shared_refusal_and_language_templates_allowed": True,
            "images_included": False, "real_species_claims": False}
