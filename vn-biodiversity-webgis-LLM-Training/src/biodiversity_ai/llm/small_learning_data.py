"""Sixteen independently authored training probes, disjoint from reading-v1 dev cases."""

from biodiversity_ai.assistant.entity_matching import normalize
from biodiversity_ai.llm.instruction_data import REFUSAL, render_prompt
from biodiversity_ai.llm.training_data import records_hash

DATA_VERSION = "small-learning-train-v1"
PROTECTED_DEVELOPMENT_SHA256 = "4551c8fd7477a748064aa5572f771ab97039e5d9516b13e6b0cf10c7745af757"


def training_cases():
    rows = []

    def add(identity, name, section, question, content, answer, spans=(), pair=None,
            evidence=None, refusal=False):
        evidence = ([{"number": 1, "title": f"{name} - {section}", "content": content,
                      "source_name": "self_authored_synthetic_training_probe"}]
                    if evidence is None else evidence)
        rows.append({"example_id": identity, "partition": "train", "question": question,
                     "history": [], "evidence": evidence, "approved": True,
                     "approved_answer": answer, "expected_answer": answer,
                     "required_spans": list(spans), "forbidden_spans": [],
                     "required_citations": [] if refusal else [str(evidence[-1]["number"])],
                     "expected_refusal": refusal, "should_abstain": refusal,
                     "pair_id": pair, "entity_ids": [f"synthetic:{name}"],
                     "synthetic": True, "training_permitted": True,
                     "human_scientific_review": False, "fixture_version": DATA_VERSION})

    name = "Loài thực nghiệm Một"
    for length in (13, 46):
        add(f"train-size-{length}", name, "identification", f"{name} có đặc điểm nhận dạng như thế nào?",
            f"{name}\nVỏ dài {length} mm.", f"Vỏ dài {length} mm. [1]", [f"{length} mm"], "train-size")
    name = "Loài thực nghiệm Hai"
    for index, location in enumerate(("Quảng Bình", "Ninh Thuận")):
        add(f"train-location-{index}", name, "distribution", f"{name} phân bố ở đâu?",
            f"{name}\nGhi nhận tại {location}.", f"Ghi nhận tại {location}. [1]", [location], "train-location")
    name = "Loài thực nghiệm Ba"
    for index, activity in enumerate(("sáng sớm", "chiều tối")):
        add(f"train-activity-{index}", name, "biology_ecology",
            f"Sinh học và sinh thái của {name} có gì đáng chú ý?",
            f"{name}\nKiếm ăn lúc {activity}.", f"Kiếm ăn lúc {activity}. [1]", [activity], "train-activity")
    name = "Loài thực nghiệm Bốn"
    for status in ("NT", "LC"):
        add(f"train-status-{status}", name, "conservation", f"Tình trạng và biện pháp bảo tồn {name} là gì?",
            f"{name}\nTình trạng: {status}. Biện pháp: Giữ nơi sinh sản.",
            f"Tình trạng: {status}. Biện pháp: Giữ nơi sinh sản. [1]",
            [status, "Giữ nơi sinh sản"], "train-status")
    name = "Loài thực nghiệm Năm"
    for index, use in enumerate(("Làm mẫu quan sát", "Nghiên cứu cấu trúc vỏ")):
        add(f"train-use-{index}", name, "value_and_use", f"{name} có giá trị hoặc công dụng gì?",
            f"{name}\n{use}.", f"{use}. [1]", [use], "train-use")
    name = "Loài thực nghiệm Sáu"
    for index, fact in enumerate(("Có cánh", "Không có cánh")):
        add(f"train-negation-{index}", name, "identification", f"{name} có đặc điểm nhận dạng như thế nào?",
            f"{name}\n{fact}.", f"{fact}. [1]", [fact], "train-negation")
        rows[-1]["exact_claim"] = fact
    name = "Loài thực nghiệm Bảy"
    question = f"{name} phân bố ở đâu?"
    add("train-no-evidence", name, "distribution", question, "", REFUSAL,
        evidence=[], refusal=True)
    add("train-wrong-entity", name, "distribution", question, "", REFUSAL, evidence=[
        {"number": 1, "title": "Loài thực nghiệm Tám - distribution", "content": "Ghi nhận tại Quảng Bình.",
         "source_name": "synthetic"}], refusal=True)
    add("train-wrong-section", name, "distribution", question, "", REFUSAL, evidence=[
        {"number": 1, "title": f"{name} - identification", "content": "Vỏ dài 29 mm.",
         "source_name": "synthetic"}], refusal=True)
    name = "Loài thực nghiệm Chín"
    add("train-citation-two", name, "identification", f"{name} có đặc điểm nhận dạng như thế nào?", "",
        "Vỏ dài 29 mm. [2]", ["29 mm"], evidence=[
            {"number": 1, "title": "Loài thực nghiệm Mười - identification", "content": "Vỏ dài 82 mm.", "source_name": "synthetic"},
            {"number": 2, "title": f"{name} - identification", "content": "Vỏ dài 29 mm.", "source_name": "synthetic"}])
    return rows


def validate_split(train, development):
    if len(train) != 16 or len(development) != 17:
        raise ValueError("Expected exactly 16 train probes and the preserved 17 development probes")
    if any(r.get("training_permitted") is not True or r.get("partition") != "train" for r in train):
        raise ValueError("Training may only consume explicitly permitted train probes")
    if any(r.get("training_permitted") is not False or r.get("partition") != "validation" for r in development):
        raise ValueError("Development probes must stay excluded from training")
    if records_hash(development) != PROTECTED_DEVELOPMENT_SHA256:
        raise ValueError("The protected 17 development records have changed")
    for group in (train, development):
        if len({r["example_id"] for r in group}) != len(group):
            raise ValueError("Duplicate probe IDs")
    for getter in (lambda r: r["example_id"], render_prompt, lambda r: normalize(r["question"])):
        if {getter(r) for r in train} & {getter(r) for r in development}:
            raise ValueError("Train/development ID, prompt or question overlap")
    names = lambda rows: {normalize(e["title"].rsplit(" - ", 1)[0]) for r in rows for e in r["evidence"]}
    if names(train) & names(development):
        raise ValueError("Train/development synthetic entity overlap")
    answers = lambda rows: {normalize(r["expected_answer"]) for r in rows if not r["expected_refusal"]}
    if answers(train) & answers(development):
        raise ValueError("Answerable train/development targets overlap")
    return {"train_cases": len(train), "development_cases": len(development),
            "train_records_sha256": records_hash(train),
            "development_records_sha256": records_hash(development),
            "shared_refusal_template_allowed": True, "development_is_final_test": False}
