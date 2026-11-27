"""Train and evaluate native STAC_BOT checkpoints, without external base models."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
import math
from pathlib import Path
import platform

import torch
from tokenizers import Tokenizer

from biodiversity_ai.llm.instruction_data import (
    CITATION, PROMPT_VERSION, encode_example, entities, read_jsonl, render_prompt,
)
from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
from biodiversity_ai.llm.training_data import file_hash
from biodiversity_ai.llm.evidence_policy import GUARD_VERSION, banned_ngram_tokens, output_diagnostics, repetition_detected


def atomic_save(payload, path):
    temporary = path.with_suffix(path.suffix + ".tmp")
    torch.save(payload, temporary)
    temporary.replace(path)


def load_model(checkpoint_path, config, tokenizer_path, device):
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    settings = TransformerSettings.from_config(config, tokenizer.get_vocab_size())
    checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    manifest = checkpoint["manifest"]
    for key, path in [("config_sha256", config), ("tokenizer_sha256", tokenizer_path)]:
        if manifest.get(key) != file_hash(path):
            raise ValueError(f"Checkpoint does not match {key}; do not rebuild tokenizer")
    model = StacTransformer(settings).to(device)
    model.load_state_dict(checkpoint["model"], strict=True)
    if not all(torch.isfinite(p).all() for p in model.parameters()):
        raise ValueError("Non-finite checkpoint weights")
    return model, tokenizer, checkpoint


def batch_tensors(rows, pad, device):
    length = max(len(r["input_ids"]) for r in rows)
    x = torch.full((len(rows), length), pad, dtype=torch.long, device=device)
    y = torch.full_like(x, -100)
    for i, row in enumerate(rows):
        n = len(row["input_ids"])
        x[i, :n] = torch.tensor(row["input_ids"], device=device)
        y[i, :n] = torch.tensor(row["labels"], device=device)
    return x, y


@torch.inference_mode()
def evaluate_loss(model, rows, batch_size, pad, device):
    was_training = model.training
    model.eval()
    total, tokens = 0.0, 0
    for start in range(0, len(rows), batch_size):
        x, y = batch_tensors(rows[start:start + batch_size], pad, device)
        _, loss = model(x, y)
        count = int((y != -100).sum())
        total += float(loss) * count
        tokens += count
    model.train(was_training)
    if not tokens or not math.isfinite(total):
        raise ValueError("Invalid validation loss or zero supervised tokens")
    return total / tokens


def verified_rows(directory, tokenizer_path, context):
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("status") != "ready_for_training"
            or manifest["tokenizer_sha256"] != file_hash(tokenizer_path)
            or manifest["context_length"] != context
            or manifest["prompt_version"] != PROMPT_VERSION):
        raise ValueError("SFT tokenizer/context/prompt mismatch")
    result = {}
    for part in ("train", "validation"):
        path = directory / f"{part}.jsonl"
        if file_hash(path) != manifest["output_sha256"][part]:
            raise ValueError(f"Changed SFT partition: {part}")
        result[part] = list(read_jsonl(path))
        if not result[part]:
            raise ValueError(f"Empty SFT partition: {part}")
        for row in result[part]:
            ids, labels = row["input_ids"], row["labels"]
            if len(ids) != len(labels) or not 0 < len(ids) <= context or all(v == -100 for v in labels):
                raise ValueError(f"Invalid token/label layout: {row['example_id']}")
            encoded = encode_example(row, tokenizer, context)
            if encoded is None or encoded["input_ids"] != ids or encoded["labels"] != labels:
                raise ValueError(f"Stored tokens or labels differ from prompt/answer: {row['example_id']}")
    return result, manifest


def train(args):
    if args.output_directory.exists():
        raise FileExistsError(args.output_directory)
    if args.epochs < 1 or args.batch_size < 1 or args.learning_rate <= 0:
        raise ValueError("Positive epochs, batch size and learning rate required")
    device = torch.device(args.device)
    torch.manual_seed(args.seed)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("Enable CUDA before training")
    model, tokenizer, parent = load_model(args.checkpoint, args.config, args.tokenizer, device)
    rows, data_manifest = verified_rows(args.dataset_directory, args.tokenizer, model.config.context_length)
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Missing <pad>")
    # A held-out SFT entity must not have appeared in pretraining train text.
    pretrain_entities = {r["entity_id"] for r in read_jsonl(args.corpus_directory / "train/pretraining.jsonl")}
    if pretrain_entities & set().union(*(entities(r) for r in rows["validation"])):
        raise ValueError("SFT validation entities appeared in pretraining train")
    corpus_report = json.loads((args.corpus_directory / "audit-report.json").read_text(encoding="utf-8"))
    if parent["manifest"].get("corpus_output_sha256") != corpus_report["output_sha256"]:
        raise ValueError("Wrong pretraining corpus provenance")
    for part, expected in corpus_report["output_sha256"].items():
        if file_hash(args.corpus_directory / part / "pretraining.jsonl") != expected:
            raise ValueError(f"Changed pretraining corpus: {part}")
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.learning_rate, weight_decay=0.1)
    batches = math.ceil(len(rows["train"]) / args.batch_size)
    total_steps = batches * args.epochs
    manifest = {"model_id": "stac-bot", "stage": "instruction_fine_tuning",
                "initialization": "continued_native_checkpoint", "settings": asdict(model.config),
                "config_sha256": file_hash(args.config), "tokenizer_sha256": file_hash(args.tokenizer),
                "corpus_output_sha256": corpus_report["output_sha256"],
                "parent_checkpoint_sha256": file_hash(args.checkpoint),
                "sft_manifest_sha256": file_hash(args.dataset_directory / "manifest.json"),
                "prompt_version": PROMPT_VERSION, "seed": args.seed,
                "batch_size": args.batch_size, "epochs": args.epochs,
                "learning_rate": args.learning_rate, "total_steps": total_steps,
                "environment": {"python": platform.python_version(), "torch": str(torch.__version__),
                                "device": str(device)}, "test_used": False}
    manifest["code_sha256"] = {name: file_hash(Path(__file__).parent / name)
                               for name in ("instruction_training.py", "instruction_data.py", "stac_transformer.py", "evidence_policy.py")}
    args.output_directory.mkdir(parents=True)
    (args.output_directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    baseline = evaluate_loss(model, rows["validation"], args.batch_size, pad, device)
    best, best_step, step, history = baseline, 0, 0, []

    def save(name, epoch):
        atomic_save({"model": model.state_dict(), "optimizer": optimizer.state_dict(),
                     "step": step, "epoch": epoch, "best_validation_loss": best,
                     "manifest": manifest, "rng_state": torch.get_rng_state(),
                     "cuda_rng_state": torch.cuda.get_rng_state_all() if device.type == "cuda" else []},
                    args.output_directory / name)

    save("best.pt", 0)
    for epoch in range(1, args.epochs + 1):
        order = torch.randperm(len(rows["train"]), generator=torch.Generator().manual_seed(args.seed + epoch)).tolist()
        weighted, tokens = 0.0, 0
        model.train()
        for start in range(0, len(order), args.batch_size):
            chosen = [rows["train"][i] for i in order[start:start + args.batch_size]]
            x, y = batch_tensors(chosen, pad, device)
            progress = step / max(1, total_steps - 1)
            lr = args.learning_rate * (0.1 + 0.9 * (1 + math.cos(math.pi * progress)) / 2)
            for group in optimizer.param_groups:
                group["lr"] = lr
            optimizer.zero_grad(set_to_none=True)
            _, loss = model(x, y)
            if not torch.isfinite(loss):
                raise RuntimeError(f"Non-finite training loss: step {step}")
            loss.backward()
            norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
            optimizer.step()
            step += 1
            n = int((y != -100).sum())
            weighted += float(loss.detach()) * n
            tokens += n
        val = evaluate_loss(model, rows["validation"], args.batch_size, pad, device)
        improved = val < best
        best = min(best, val)
        item = {"epoch": epoch, "step": step, "train_loss": weighted / tokens,
                "validation_loss": val, "answer_token_perplexity": math.exp(min(val, 80)),
                "learning_rate": lr, "last_gradient_norm": float(norm)}
        history.append(item)
        print(json.dumps(item), flush=True)
        if improved:
            best_step = step
            save("best.pt", epoch)
        save("latest.pt", epoch)
        (args.output_directory / "metrics.json").write_text(
            json.dumps({"baseline_validation_loss": baseline, "epochs": history,
                        "best_validation_loss": best, "best_step": best_step,
                        "baseline_included_in_selection": True,
                        "quality_established": False}, indent=2), encoding="utf-8")
    return manifest


@torch.inference_mode()
def generate(model, tokenizer, row, max_new_tokens, no_repeat_ngram_size=4, repetition_penalty=1.1):
    prefix = tokenizer.encode(render_prompt(row), add_special_tokens=False).ids
    room = model.config.context_length - len(prefix)
    if room <= 0:
        return {"answer": "", "finish_reason": "prompt_exceeds_context",
                "prompt_tokens": len(prefix), "generated_tokens": 0}
    eos = tokenizer.token_to_id("<eos>")
    if eos is None:
        raise ValueError("Missing <eos>")
    generated, reason = [], "token_limit"
    device = next(model.parameters()).device
    for _ in range(min(room, max_new_tokens)):
        x = torch.tensor([prefix + generated], device=device)
        logits, _ = model(x)
        scores = logits[0, -1].clone()
        if not torch.isfinite(scores).all():
            raise ValueError("Non-finite generation logits")
        for token_id in set(generated):
            scores[token_id] = (scores[token_id] * repetition_penalty if scores[token_id] < 0
                                else scores[token_id] / repetition_penalty)
        if no_repeat_ngram_size:
            for token_id in banned_ngram_tokens(generated, no_repeat_ngram_size) - {eos}:
                scores[token_id] = -float("inf")
        specials = ("<pad>", "<unk>", "<bos>", "<system>", "<user>", "<assistant>") if no_repeat_ngram_size or repetition_penalty > 1 else ()
        for special in specials:
            special_id = tokenizer.token_to_id(special)
            if special_id is not None:
                scores[special_id] = -float("inf")
        if not torch.isfinite(scores).any():
            reason = "no_valid_token"
            break
        token = int(scores.argmax())
        generated.append(token)
        if token == eos:
            reason = "eos"
            break
        if no_repeat_ngram_size and repetition_detected(tokenizer.decode(generated, skip_special_tokens=True)):
            reason = "repetition_stopped"
            break
    if reason != "eos" and len(generated) == room:
        reason = "context_limit"
    answer = tokenizer.decode(generated, skip_special_tokens=True).strip()
    return {"answer": answer, "finish_reason": reason, "prompt_tokens": len(prefix),
            "generated_tokens": len(generated),
            **output_diagnostics(answer, row.get("evidence", []), row["question"], row.get("history", []))}


def evaluate(args):
    if args.output_directory.exists():
        raise FileExistsError(args.output_directory)
    if args.max_new_tokens < 1:
        raise ValueError("Positive token budget required")
    no_repeat = getattr(args, "no_repeat_ngram_size", 4)
    penalty = getattr(args, "repetition_penalty", 1.1)
    if no_repeat < 0 or penalty < 1 or not math.isfinite(penalty):
        raise ValueError("Invalid decoding controls")
    rows = list(read_jsonl(args.input))
    if not rows or len({r["example_id"] for r in rows}) != len(rows):
        raise ValueError("Evaluation must have unique, nonempty examples")
    if any(r.get("partition") != args.partition for r in rows):
        raise ValueError("Evaluation partition mismatch")
    if args.partition == "test" and not args.final_test:
        raise ValueError("Use --final-test explicitly; never use test to tune")
    retrieval_hash = None
    if args.evidence_mode == "retrieved":
        if not args.retrieval_manifest:
            raise ValueError("Retrieved mode requires --retrieval-manifest, not a relabeled oracle input")
        retrieval = json.loads(args.retrieval_manifest.read_text(encoding="utf-8"))
        if (retrieval.get("predictions_sha256") != file_hash(args.input)
                or retrieval.get("partition") != args.partition
                or retrieval.get("gold_used_for_selection") is not False):
            raise ValueError("Missing or mismatched retrieval-run provenance")
        retrieval_hash = file_hash(args.retrieval_manifest)
    device = torch.device(args.device)
    args.output_directory.mkdir(parents=True)
    checkpoint_hashes, summary = {}, {}
    for name, path in [("baseline", args.baseline), ("candidate", args.checkpoint)]:
        model, tokenizer, checkpoint = load_model(path, args.config, args.tokenizer, device)
        version = checkpoint["manifest"].get("prompt_version")
        if version and version != PROMPT_VERSION:
            raise ValueError("Checkpoint used a different prompt version")
        model.eval()
        checkpoint_hashes[name] = file_hash(path)
        counts = Counter()
        with (args.output_directory / f"{name}-predictions.jsonl").open("x", encoding="utf-8") as stream:
            for index, row in enumerate(rows, 1):
                result = generate(model, tokenizer, row, args.max_new_tokens, no_repeat, penalty)
                citations = set(CITATION.findall(result["answer"]))
                numbers = {str(e["number"]) for e in row.get("evidence", [])}
                counts["examples"] += 1
                counts[result["finish_reason"]] += 1
                counts["invalid_citation"] += bool(citations - numbers)
                counts["no_citation"] += not citations
                counts["repetition_detected"] += result.get("repetition_detected", False)
                counts["lexically_supported"] += result.get("lexically_supported", False)
                counts["informative_answer"] += result.get("informative_answer", False)
                counts["guard_intervened"] += bool(result.get("guard_reason"))
                counts["reference_requires_review"] += row.get("evaluation_reference_status") == "requires_review_after_retrieval"
                stream.write(json.dumps({**row, **result, "checkpoint_sha256": checkpoint_hashes[name],
                                         "review": {"correct_entity": None, "correct_intent": None,
                                                    "grounded": None, "complete": None,
                                                    "factual_correct": None, "citation_supported": None,
                                                    "hallucinated": None, "repeated": None,
                                                    "appropriate_abstention": None}}, ensure_ascii=False) + "\n")
                stream.flush()
                print(f"{name}: {index}/{len(rows)}", flush=True)
        summary[name] = dict(counts)
        del model, checkpoint
        if device.type == "cuda":
            torch.cuda.empty_cache()
    report = {"status": "awaiting_factuality_review", "partition": args.partition,
              "evidence_mode": args.evidence_mode, "input_sha256": file_hash(args.input),
              "retrieval_manifest_sha256": retrieval_hash,
              "checkpoints": checkpoint_hashes, "prompt_version": PROMPT_VERSION,
              "max_new_tokens": args.max_new_tokens, "mechanical": summary,
              "guard_version": GUARD_VERSION,
              "decoding": {"no_repeat_ngram_size": no_repeat, "repetition_penalty": penalty},
              "generation_code_sha256": {name: file_hash(Path(__file__).parent / name)
                                         for name in ("instruction_training.py", "evidence_policy.py")},
              "limitations": ["Citation numbers do not establish claim support.",
                              "answer is the raw model output; guarded_answer may be a deterministic refusal.",
                              "Lexical support is conservative string matching, not factual accuracy.",
                              "Retrieved answer/refusal labels require review against the NEW evidence.",
                              "Provided evidence is not end-to-end retrieval evaluation.",
                              "Retrieval predictions require a separately saved retrieval run."]}
    (args.output_directory / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    training = sub.add_parser("train")
    evaluation = sub.add_parser("evaluate")
    for command in (training, evaluation):
        command.add_argument("--checkpoint", type=Path, required=True)
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--tokenizer", type=Path, required=True)
        command.add_argument("--output-directory", type=Path, required=True)
        command.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    training.add_argument("--dataset-directory", type=Path, required=True)
    training.add_argument("--corpus-directory", type=Path, required=True)
    training.add_argument("--epochs", type=int, default=3)
    training.add_argument("--batch-size", type=int, default=4)
    training.add_argument("--learning-rate", type=float, default=3e-5)
    training.add_argument("--seed", type=int, default=3407)
    evaluation.add_argument("--baseline", type=Path, required=True)
    evaluation.add_argument("--input", type=Path, required=True)
    evaluation.add_argument("--partition", choices=("validation", "test"), default="validation")
    evaluation.add_argument("--evidence-mode", choices=("provided", "retrieved"), required=True)
    evaluation.add_argument("--max-new-tokens", type=int, default=128)
    evaluation.add_argument("--no-repeat-ngram-size", type=int, default=4)
    evaluation.add_argument("--repetition-penalty", type=float, default=1.1)
    evaluation.add_argument("--final-test", action="store_true")
    evaluation.add_argument("--retrieval-manifest", type=Path)
    args = parser.parse_args()
    result = train(args) if args.command == "train" else evaluate(args)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
