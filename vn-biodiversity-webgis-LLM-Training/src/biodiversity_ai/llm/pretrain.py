"""Explicit STAC_BOT causal-language-model pilot; never loads pretrained weights."""

import argparse
import json
import math
from pathlib import Path
import platform

import torch
from torch.utils.data import DataLoader, Dataset
from tokenizers import Tokenizer

from biodiversity_ai.llm.stac_transformer import StacTransformer, TransformerSettings
from biodiversity_ai.llm.training_data import file_hash, iter_texts, load_approved_corpus


class DocumentBlocks(Dataset):
    def __init__(self, path: Path, tokenizer: Tokenizer, context_length: int):
        eos = tokenizer.token_to_id("<eos>")
        if eos is None:
            raise ValueError("Missing <eos> token")
        self.blocks = []
        for text in iter_texts(path):
            ids = tokenizer.encode(text, add_special_tokens=False).ids + [eos]
            for start in range(0, len(ids) - 1, context_length):
                block = ids[start:start + context_length + 1]
                if len(block) >= 2:
                    self.blocks.append(block)
        if not self.blocks:
            raise ValueError(f"No training examples in {path}")

    def __len__(self):
        return len(self.blocks)

    def __getitem__(self, index):
        return self.blocks[index]


def collate(blocks, pad_id):
    length = max(len(block) - 1 for block in blocks)
    inputs = torch.full((len(blocks), length), pad_id, dtype=torch.long)
    labels = torch.full((len(blocks), length), -100, dtype=torch.long)
    for index, block in enumerate(blocks):
        size = len(block) - 1
        inputs[index, :size] = torch.tensor(block[:-1])
        labels[index, :size] = torch.tensor(block[1:])
    return inputs, labels


@torch.no_grad()
def validation_loss(model, loader, device):
    was_training = model.training
    model.eval()
    weighted_loss = 0.0
    tokens = 0
    for inputs, labels in loader:
        inputs, labels = inputs.to(device), labels.to(device)
        _, loss = model(inputs, labels)
        valid = int((labels != -100).sum().item())
        weighted_loss += float(loss.item()) * valid
        tokens += valid
    model.train(was_training)
    if not tokens or not math.isfinite(weighted_loss):
        raise ValueError("Validation requires finite loss and supervised tokens")
    return weighted_loss / tokens


def run(args):
    args.resume = getattr(args, "resume", None)
    args.minimum_lr_ratio = getattr(args, "minimum_lr_ratio", 0.1)
    args.allow_corpus_transition = getattr(args, "allow_corpus_transition", False)
    if args.allow_corpus_transition and not args.resume:
        raise ValueError("A corpus transition requires an existing native checkpoint")
    if args.output_directory.exists():
        raise FileExistsError(f"Refusing to overwrite: {args.output_directory}")
    if args.max_steps < 1 or args.batch_size < 1 or args.learning_rate <= 0:
        raise ValueError("Training steps, batch size and learning rate must be positive")
    report = load_approved_corpus(args.corpus_directory, args.approval)
    tokenizer_file = args.tokenizer_directory / "tokenizer.json"
    tokenizer_manifest = json.loads(
        (args.tokenizer_directory / "manifest.json").read_text(encoding="utf-8")
    )
    if (file_hash(tokenizer_file) != tokenizer_manifest.get("tokenizer_sha256")
            or (not args.allow_corpus_transition
                and tokenizer_manifest.get("corpus_output_sha256") != report["output_sha256"])
            or tokenizer_manifest.get("config_sha256") != file_hash(args.config)):
        raise ValueError("Tokenizer and corpus/config snapshots do not match")
    tokenizer = Tokenizer.from_file(str(tokenizer_file))
    pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("Missing <pad> token")
    settings = TransformerSettings.from_config(args.config, tokenizer.get_vocab_size())
    train = DocumentBlocks(args.corpus_directory / "train/pretraining.jsonl", tokenizer,
                           settings.context_length)
    validation = DocumentBlocks(args.corpus_directory / "validation/pretraining.jsonl", tokenizer,
                                settings.context_length)
    torch.manual_seed(args.seed)
    device = torch.device(args.device)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA was requested but is unavailable")
    model = StacTransformer(settings).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.learning_rate, weight_decay=0.1)
    epoch, consumed, start_step = 0, 0, 0
    restored = None
    if args.resume:
        restored = torch.load(args.resume, map_location="cpu", weights_only=True)
        old = restored["manifest"]
        if old.get("stage") == "instruction_fine_tuning":
            raise ValueError("Choose a pretraining checkpoint, not an SFT checkpoint")
        if (old.get("config_sha256") != file_hash(args.config)
                or old.get("tokenizer_sha256") != file_hash(tokenizer_file)
                or (not args.allow_corpus_transition
                    and old.get("corpus_output_sha256") != report["output_sha256"])):
            raise ValueError("Resume checkpoint does not match corpus/config/tokenizer")
        if old.get("batch_size") != args.batch_size or old.get("seed") != args.seed:
            raise ValueError("Keep batch size and seed when resuming")
        model.load_state_dict(restored["model"])
        optimizer.load_state_dict(restored["optimizer"])
        for state in optimizer.state.values():
            for key, value in state.items():
                if isinstance(value, torch.Tensor) and key != "step":
                    state[key] = value.to(device)
        start_step = restored["step"]
        epoch, consumed = restored.get("data_epoch", 0), restored.get("batches_consumed", 0)
        if args.allow_corpus_transition:
            epoch, consumed = 0, 0
        if args.max_steps <= start_step:
            raise ValueError("max-steps must exceed checkpoint step")

    def make_loader(data_epoch):
        return DataLoader(train, batch_size=args.batch_size, shuffle=True,
                          generator=torch.Generator().manual_seed(args.seed + data_epoch),
                          collate_fn=lambda blocks: collate(blocks, pad))

    train_loader = make_loader(epoch)
    validation_loader = DataLoader(validation, batch_size=args.batch_size, shuffle=False,
                                   generator=torch.Generator().manual_seed(args.seed),
                                   collate_fn=lambda blocks: collate(blocks, pad))
    args.output_directory.mkdir(parents=True, exist_ok=False)
    manifest = {"model_id": "stac-bot", "initialization": "random_weights",
                "pretrained_checkpoint": None, "config_sha256": file_hash(args.config),
                "corpus_output_sha256": report["output_sha256"],
                "tokenizer_sha256": file_hash(tokenizer_file), "seed": args.seed,
                "device": str(device), "training_blocks": len(train),
                "validation_blocks": len(validation), "max_steps": args.max_steps,
                "batch_size": args.batch_size, "learning_rate": args.learning_rate,
                "stage": "pretraining", "start_step": start_step,
                "resume_checkpoint_sha256": file_hash(args.resume) if args.resume else None,
                "resume_mode": ("approved_corpus_transition_data_restart" if args.allow_corpus_transition
                                else "saved_data_cursor" if restored and "data_epoch" in restored
                                else "legacy_data_restart" if restored else "random_initialization"),
                "parent_corpus_output_sha256": restored["manifest"].get("corpus_output_sha256") if restored else None,
                "tokenizer_training_corpus_sha256": tokenizer_manifest.get("corpus_output_sha256"),
                "schedule": "cosine_for_this_continuation", "minimum_lr_ratio": args.minimum_lr_ratio,
                "environment": {"python": platform.python_version(), "torch": str(torch.__version__)},
                "settings": {key: getattr(settings, key) for key in settings.__dataclass_fields__},
                "test_used_for_selection": False}
    manifest["code_sha256"] = {name: file_hash(Path(__file__).parent / name)
                               for name in ("pretrain.py", "stac_transformer.py", "training_data.py")}
    (args.output_directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    history = []
    iterator = iter(train_loader)
    for _ in range(consumed):
        next(iterator)
    if restored:
        torch.set_rng_state(restored["rng_state"])
        if device.type == "cuda" and restored.get("cuda_rng_state"):
            torch.cuda.set_rng_state_all(restored["cuda_rng_state"])
    best = validation_loss(model, validation_loader, device)
    total_loss = total_tokens = tokens_this_run = 0

    def save_checkpoint(name, step):
        target = args.output_directory / name
        temporary = target.with_suffix(".pt.tmp")
        torch.save({"step": step, "model": model.state_dict(),
                    "optimizer": optimizer.state_dict(), "rng_state": torch.get_rng_state(),
                    "cuda_rng_state": torch.cuda.get_rng_state_all() if device.type == "cuda" else [],
                    "data_epoch": epoch, "batches_consumed": consumed,
                    "best_validation_loss": best, "manifest": manifest}, temporary)
        temporary.replace(target)

    save_checkpoint("best.pt", start_step)
    model.train()
    for step in range(start_step + 1, args.max_steps + 1):
        try:
            inputs, labels = next(iterator)
        except StopIteration:
            epoch += 1
            consumed = 0
            train_loader = make_loader(epoch)
            iterator = iter(train_loader)
            inputs, labels = next(iterator)
        consumed += 1
        inputs, labels = inputs.to(device), labels.to(device)
        optimizer.zero_grad(set_to_none=True)
        progress = (step - start_step - 1) / max(1, args.max_steps - start_step - 1)
        lr = args.learning_rate * (args.minimum_lr_ratio + (1 - args.minimum_lr_ratio)
                                   * (1 + math.cos(math.pi * progress)) / 2)
        for group in optimizer.param_groups:
            group["lr"] = lr
        _, loss = model(inputs, labels)
        if not torch.isfinite(loss):
            raise RuntimeError(f"Non-finite loss at step {step}")
        loss.backward()
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
        optimizer.step()
        n = int((labels != -100).sum())
        total_loss += float(loss.detach()) * n
        total_tokens += n
        tokens_this_run += n
        if step % args.evaluate_every == 0 or step == args.max_steps:
            val = validation_loss(model, validation_loader, device)
            if not math.isfinite(val):
                raise RuntimeError(f"Non-finite validation loss at step {step}")
            item = {"step": step, "train_loss": total_loss / total_tokens,
                    "validation_loss": val, "validation_perplexity": math.exp(min(val, 80)),
                    "learning_rate": lr, "last_gradient_norm": float(norm),
                    "tokens_seen_this_run": tokens_this_run}
            if val < best:
                best = val
                save_checkpoint("best.pt", step)
            history.append(item)
            print(json.dumps(item), flush=True)
            (args.output_directory / "metrics.json").write_text(
                json.dumps(history, indent=2), encoding="utf-8"
            )
            total_loss = total_tokens = 0
        if step % args.save_every == 0 or step == args.max_steps:
            save_checkpoint(f"checkpoint-{step}.pt", step)
            save_checkpoint("latest.pt", step)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-directory", type=Path, required=True)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--tokenizer-directory", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("configs/transformer.json"))
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--max-steps", type=int, default=100)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--learning-rate", type=float, default=3e-4)
    parser.add_argument("--evaluate-every", type=int, default=25)
    parser.add_argument("--save-every", type=int, default=50)
    parser.add_argument("--seed", type=int, default=3407)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--allow-corpus-transition", action="store_true",
                        help="Explicitly continue on a newly approved corpus with the SAME tokenizer/config")
    parser.add_argument("--minimum-lr-ratio", type=float, default=0.1)
    args = parser.parse_args()
    if args.evaluate_every < 1 or args.save_every < 1 or not 0 < args.minimum_lr_ratio <= 1:
        parser.error("Evaluation and save intervals must be positive")
    run(args)


if __name__ == "__main__":
    main()
