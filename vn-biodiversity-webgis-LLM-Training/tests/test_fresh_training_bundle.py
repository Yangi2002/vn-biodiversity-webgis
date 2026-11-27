import importlib.util
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZipFile

import pytest

from biodiversity_ai.llm.fresh_training import commands, verify_bundle
from biodiversity_ai.llm.training_data import file_hash


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_plan_starts_from_random_weights_and_evaluates_new_sft(tmp_path):
    root, output = tmp_path / "input", tmp_path / "new-run"
    write(root / "configs/transformer.json", {"generator": {"context_length": 512}})
    plan = commands(root, output, 4000, 3, 4)
    assert plan[0][3] == "biodiversity_ai.llm.instruction_data"
    pretrain = plan[1]
    assert pretrain[3] == "biodiversity_ai.llm.pretrain"
    assert "--resume" not in pretrain
    assert "--allow-corpus-transition" not in pretrain
    assert plan[2][plan[2].index("--checkpoint") + 1] == str(output / "pretraining/best.pt")
    for evaluation in plan[-2:]:
        assert evaluation[evaluation.index("--checkpoint") + 1] == str(output / "sft/best.pt")
        assert evaluation[evaluation.index("--baseline") + 1] == str(output / "pretraining/best.pt")
        assert evaluation[evaluation.index("--partition") + 1] == "validation"
        assert "--final-test" not in evaluation


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / "bundle"
    hashes = {}
    for part in ("train", "validation", "test"):
        path = root / "corpus-v3" / part / "pretraining.jsonl"
        write(path, {"text": part})
        hashes[part] = file_hash(path)
    audit = root / "corpus-v3/audit-report.json"
    write(audit, {"status": "exported_pending_manual_quality_review",
                  "cross_partition_leakage": [], "output_sha256": hashes})
    write(root / "training-approval.json", {
        "approved_for_training": True, "report_sha256": file_hash(audit),
        "reviewer": "test fixture owner", "quality_review_notes": "test fixture"})
    manifest = {"initialization": "random_weights",
                "files_sha256": {p.relative_to(root).as_posix(): file_hash(p)
                                 for p in root.rglob("*") if p.is_file()}}
    write(root / "bundle-manifest.json", manifest)
    return root


def test_intact_approved_bundle_passes(bundle):
    assert verify_bundle(bundle)["initialization"] == "random_weights"


def test_mutated_input_fails_before_training(bundle):
    (bundle / "corpus-v3/train/pretraining.jsonl").write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_bundle(bundle)


def test_old_checkpoint_in_input_is_rejected(bundle):
    (bundle / "old.pt").write_bytes(b"old weights")
    with pytest.raises(ValueError, match="must not contain"):
        verify_bundle(bundle)


def test_manifest_cannot_reference_outside_bundle(bundle):
    manifest = json.loads((bundle / "bundle-manifest.json").read_text(encoding="utf-8"))
    manifest["files_sha256"]["../outside.json"] = "irrelevant"
    write(bundle / "bundle-manifest.json", manifest)
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_bundle(bundle)


def test_unapproved_corpus_is_rejected_even_if_bundle_hashes_match(bundle):
    approval = json.loads((bundle / "training-approval.json").read_text(encoding="utf-8"))
    approval["approved_for_training"] = False
    write(bundle / "training-approval.json", approval)
    manifest = json.loads((bundle / "bundle-manifest.json").read_text(encoding="utf-8"))
    manifest["files_sha256"]["training-approval.json"] = file_hash(bundle / "training-approval.json")
    write(bundle / "bundle-manifest.json", manifest)
    with pytest.raises(ValueError, match="approval"):
        verify_bundle(bundle)


def test_generated_notebook_uses_only_fresh_runner():
    script = Path(__file__).parents[1] / "scripts/prepare_fresh_training_bundle.py"
    spec = importlib.util.spec_from_file_location("fresh_bundle_builder", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    notebook = module.notebook()
    code = "".join(notebook["cells"][1]["source"])
    compile(code, "generated-notebook", "exec")
    assert "biodiversity_ai.llm.fresh_training" in code
    assert "verify_bundle(root)" in code
    assert "--execute" in code
    assert "stac-bot-trained" not in code
    assert "Qwen" not in code


def test_packager_writes_verified_zip_without_historical_weights(bundle, tmp_path, monkeypatch):
    script = Path(__file__).parents[1] / "scripts/prepare_fresh_training_bundle.py"
    spec = importlib.util.spec_from_file_location("fresh_bundle_packaging_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    project = tmp_path / "project"
    shutil.copytree(bundle / "corpus-v3", project / "artifacts/pretraining/corpus-v3")
    write(project / "artifacts/pretraining/tokenizer-v1/tokenizer.json", {})
    write(project / "configs/transformer.json", {"generator": {"context_length": 512}})
    write(project / "src/biodiversity_ai/llm/source.json", {})
    write(project / "datasets/v0.1.0/validation/documents.jsonl", {})
    for name in ("train-v2-curated-review-v2.jsonl", "validation-v2-review.jsonl"):
        write(project / "artifacts/sft/v0.1.0" / name, {})
    write(project / "pyproject.toml", {})
    write(project / "README.md", {})
    old = project / "artifacts/models/old.pt"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"historical weights must stay out")
    report = {"corpus_audit_sha256": file_hash(bundle / "corpus-v3/audit-report.json")}
    monkeypatch.setattr(module, "review", lambda root: report)
    monkeypatch.setattr(sys, "argv", [str(script), "--project-root", str(project), "--approve-corpus"])
    module.main()
    archives = list((project / "artifacts/kaggle").glob("*.zip"))
    assert len(archives) == 1
    with ZipFile(archives[0]) as archive:
        assert not any(name.endswith((".pt", ".safetensors")) for name in archive.namelist())
        assert "STAC_BOT-fresh-training.ipynb" in archive.namelist()
        assert "sft/validation.jsonl" in archive.namelist()
        extracted = tmp_path / "extracted"
        archive.extractall(extracted)
    assert verify_bundle(extracted)["budget"] == {"steps": 4000, "epochs": 3, "batch_size": 4}
