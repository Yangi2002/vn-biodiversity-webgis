"""Measure the actual latest checkpoint; zero optimizer steps, no checkpoint selection."""

import argparse
import json
from pathlib import Path
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from biodiversity_ai.llm.ai05_evaluation import write_json
from biodiversity_ai.llm.instruction_data import read_jsonl
from biodiversity_ai.llm.source_protocol import diagnostic_gate, diagnostic_inputs
from biodiversity_ai.llm.source_repair_training import predict, validate_cache, verify_bundle
from biodiversity_ai.llm.training_data import file_hash


def run(root, output, device_name="cuda", cached=True):
    import torch
    from biodiversity_ai.llm.instruction_training import load_model

    manifest, data = verify_bundle(root)
    if manifest.get("mode") != "diagnostic":
        raise ValueError("Use a diagnostic-mode bundle")
    if output.exists() or output.with_suffix(".zip").exists() or output.resolve().is_relative_to(root.resolve()):
        raise ValueError("Choose a fresh diagnostic output outside the input bundle")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable GPU before diagnostic inference")
    model, tokenizer, checkpoint = load_model(root / "checkpoint/source.pt", root / "transformer.json", root / "tokenizer.json", device)
    checkpoint_step = checkpoint.get("step")
    del checkpoint
    model.eval()
    rows = list(read_jsonl(root / "data/diagnostic-probe.jsonl"))
    cache_audit = validate_cache(model, tokenizer, rows[0]) if cached else {"enabled": False}
    output.mkdir(parents=True)
    write_json(output / "input-manifest.json", manifest)
    shutil.copyfile(root / "data/diagnostic-probe.jsonl", output / "probe-inputs.jsonl")
    budget = manifest["budget"]["max_new_tokens"]
    print("DIAGNOSTIC ONLY: zero optimizer steps; checkpoint:", manifest["source"], flush=True)
    report = predict(model, tokenizer, rows, output / "probe-raw-predictions.jsonl", budget, cached,
                     manifest["source"]["sha256"], compare_decoding=True)
    controlled = report.pop("controlled_metrics")
    # Exposed development comparison is separate; it never proves a final-test result.
    development, parents = [], set()
    for row in sorted(data["development"], key=lambda r: r["example_id"]):
        if row["parent_example_id"] not in parents:
            development.append(row)
            parents.add(row["parent_example_id"])
        if len(development) == 16:
            break
    development_report = predict(model, tokenizer, development, output / "development-probe-predictions.jsonl",
        budget, cached, manifest["source"]["sha256"], compare_decoding=True)
    gate = diagnostic_gate(report, diagnostic_inputs(manifest), manifest["evaluation_ready"], manifest["training_data_ready"])
    write_json(output / "diagnostic-gate.json", gate)
    summary = {"status": "diagnostic_complete", "mode": "diagnostic", "optimizer_steps": 0,
        "checkpoint": manifest["source"], "checkpoint_step": checkpoint_step,
        "probe_origin": "checkpoint_training_pool", "probe_audit": manifest["diagnostic_probe_audit"],
        "raw": report, "controlled": controlled, "exposed_development_probe": development_report,
        "cache_audit": cache_audit, "large_training_permitted": gate["large_training_permitted"],
        "reading_viability_passed": gate["reading_viability_passed"], "evaluation_ready": manifest["evaluation_ready"],
        "training_data_ready": manifest["training_data_ready"],
        "validation_coverage": manifest["validation_coverage"], "donor_audit": manifest["donor_audit"],
        "ai04_complete": False, "release_ready": False,
        "application_session_memory_tested": False, "final_test_used": False,
        "limitations": ["Training-pool recall is a learning diagnostic, not held-out accuracy.",
                        "Controlled decoding and guard outputs do not replace raw model scores.",
                        "Entity/intent/fact component diagnostics are proxies; human factuality remains unreviewed."]}
    write_json(output / "diagnostic-summary.json", summary)
    shutil.copyfile(root / "evaluation-freeze.json", output / "evaluation-freeze.json")
    shutil.copyfile(root / "data/reference-review-template.jsonl", output / "reference-review-template.jsonl")
    write_json(output / "checksums.json", {p.relative_to(output).as_posix(): file_hash(p) for p in output.rglob("*") if p.is_file()})
    with ZipFile(output.with_suffix(".zip"), "x", ZIP_DEFLATED) as archive:
        for path in output.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(output).as_posix())
    print(json.dumps({"optimizer_steps": 0, "raw": report, "controlled": controlled,
                     "reading_viability_passed": gate["reading_viability_passed"],
                     "evaluation_ready": gate["evaluation_ready"],
                     "large_training_permitted": gate["large_training_permitted"]}, ensure_ascii=False, indent=2), flush=True)
    print(f"Download: {output.with_suffix('.zip')}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()
    run(args.bundle.resolve(), args.output, args.device, not args.no_cache)


if __name__ == "__main__":
    main()
