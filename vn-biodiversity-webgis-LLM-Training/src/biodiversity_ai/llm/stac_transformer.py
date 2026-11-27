"""A small causal Transformer initialized entirely from random weights.

This module defines an architecture, not a pretrained checkpoint or a trained bot.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

import torch
from torch import nn
from torch.nn import functional as F


@dataclass(frozen=True)
class TransformerSettings:
    vocab_size: int
    layers: int
    hidden_size: int
    attention_heads: int
    intermediate_size: int
    context_length: int
    dropout: float

    @classmethod
    def from_config(cls, path: Path, vocab_size: int) -> TransformerSettings:
        config = json.loads(path.read_text(encoding="utf-8"))["generator"]
        if config["initialization"] != "random_weights" or config["pretrained_checkpoint"] is not None:
            raise ValueError("STAC_BOT experiment must initialize from random weights")
        result = cls(vocab_size=vocab_size, layers=config["layers"],
                     hidden_size=config["hidden_size"], attention_heads=config["attention_heads"],
                     intermediate_size=config["intermediate_size"],
                     context_length=config["context_length"], dropout=config["dropout"])
        if (result.vocab_size < 256 or result.layers < 1 or result.context_length < 2
                or result.hidden_size < 1 or result.attention_heads < 1
                or result.intermediate_size < 1
                or result.hidden_size % result.attention_heads or not 0 <= result.dropout < 1):
            raise ValueError("Invalid Transformer dimensions")
        return result


class CausalBlock(nn.Module):
    def __init__(self, config: TransformerSettings):
        super().__init__()
        self.attention_norm = nn.LayerNorm(config.hidden_size)
        self.attention = nn.MultiheadAttention(
            config.hidden_size, config.attention_heads,
            dropout=config.dropout, batch_first=True,
        )
        self.feedforward_norm = nn.LayerNorm(config.hidden_size)
        self.feedforward = nn.Sequential(
            nn.Linear(config.hidden_size, config.intermediate_size),
            nn.GELU(),
            nn.Linear(config.intermediate_size, config.hidden_size),
            nn.Dropout(config.dropout),
        )
        self.dropout = nn.Dropout(config.dropout)

    def forward(self, x: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        normalized = self.attention_norm(x)
        attended, _ = self.attention(normalized, normalized, normalized,
                                      attn_mask=mask, need_weights=False)
        x = x + self.dropout(attended)
        return x + self.feedforward(self.feedforward_norm(x))


class StacTransformer(nn.Module):
    def __init__(self, config: TransformerSettings):
        super().__init__()
        self.config = config
        self.tokens = nn.Embedding(config.vocab_size, config.hidden_size)
        self.positions = nn.Embedding(config.context_length, config.hidden_size)
        self.blocks = nn.ModuleList(CausalBlock(config) for _ in range(config.layers))
        self.norm = nn.LayerNorm(config.hidden_size)
        self.output = nn.Linear(config.hidden_size, config.vocab_size, bias=False)
        self.output.weight = self.tokens.weight
        # A nonpersistent buffer preserves all existing checkpoint keys.
        self.register_buffer("causal_mask", torch.ones(config.context_length, config.context_length,
                                                       dtype=torch.bool).triu(1), persistent=False)
        self.apply(self._initialize)

    @staticmethod
    def _initialize(module: nn.Module) -> None:
        if isinstance(module, (nn.Linear, nn.Embedding)):
            nn.init.normal_(module.weight, mean=0.0, std=0.02)
        if isinstance(module, nn.Linear) and module.bias is not None:
            nn.init.zeros_(module.bias)

    def forward(self, input_ids: torch.Tensor, labels: torch.Tensor | None = None):
        if input_ids.ndim != 2:
            raise ValueError("Expected [batch, sequence] token IDs")
        batch, length = input_ids.shape
        if not 0 < length <= self.config.context_length:
            raise ValueError("Sequence exceeds configured context")
        if labels is not None and labels.shape != input_ids.shape:
            raise ValueError("Labels must have the same shape as input_ids")
        positions = torch.arange(length, device=input_ids.device)
        x = self.tokens(input_ids) + self.positions(positions)
        mask = self.causal_mask[:length, :length]
        for block in self.blocks:
            x = block(x, mask)
        logits = self.output(self.norm(x))
        loss = None
        if labels is not None:
            loss = F.cross_entropy(logits.reshape(batch * length, -1),
                                   labels.reshape(-1), ignore_index=-100)
        return logits, loss

    @staticmethod
    def evidence_objective(logits, labels, weights, input_ids, repeat_weight=0.05):
        """Weighted answer CE + repeated 4-gram unlikelihood, without new weights.

        Labels are already shifted once by encode_example. Candidate repeats only
        come from supervised answer history, never prompt/padding; a correct gold
        continuation is never penalized. EOS stays supervised by the CE term.
        """
        from biodiversity_ai.llm.evidence_value_focus import focused_loss
        from biodiversity_ai.llm.evidence_policy import banned_ngram_tokens

        if repeat_weight < 0 or not torch.isfinite(torch.tensor(repeat_weight)):
            raise ValueError("Invalid repetition loss weight")
        if input_ids.shape != labels.shape:
            raise ValueError("Input and already-shifted labels must align")
        ce = focused_loss(logits, labels, weights)
        batch_indices, positions, candidates = [], [], []
        for batch, gold in enumerate(labels.detach().cpu().tolist()):
            history = []
            for position, target in enumerate(gold):
                if target == -100:
                    continue
                for token in banned_ngram_tokens(history, 4) - {target}:
                    batch_indices.append(batch)
                    positions.append(position)
                    candidates.append(token)
                history.append(target)
        if candidates:
            selected = logits[batch_indices, positions].float()
            log_probs = selected.log_softmax(-1)
            token_ids = torch.tensor(candidates, device=logits.device)
            probabilities = log_probs.gather(1, token_ids[:, None]).squeeze(1).exp()
            unlikelihood = -torch.log1p(-probabilities.clamp(max=1 - 1e-6)).mean()
        else:
            unlikelihood = logits.sum() * 0
        return ce + repeat_weight * unlikelihood, {"weighted_ce": ce.detach(),
            "repeat_unlikelihood": unlikelihood.detach(), "repeat_candidates": len(candidates)}

    @torch.inference_mode()
    def forward_cached(self, input_ids: torch.Tensor, cache=None):
        """Inference-only prefill or one-token decoding with the original MHA weights.

        No new parameters, position scheme, tokenizer or checkpoint conversion.
        Cached decoding must be compared to ordinary forward before using it.
        """
        if self.training or input_ids.ndim != 2 or input_ids.shape[1] < 1:
            raise ValueError("Cached decoding requires eval mode and nonempty [batch, sequence] IDs")
        if cache is not None and (len(cache) != len(self.blocks) or input_ids.shape[1] != 1):
            raise ValueError("After prefill, decode exactly one token with one cache per layer")
        offset = cache[0][0].shape[2] if cache is not None else 0
        batch, length = input_ids.shape
        if offset + length > self.config.context_length:
            raise ValueError("Cached sequence exceeds context")
        positions = torch.arange(offset, offset + length, device=input_ids.device)
        x = self.tokens(input_ids) + self.positions(positions)
        updated = []
        heads = self.config.attention_heads
        width = self.config.hidden_size // heads
        for index, block in enumerate(self.blocks):
            normalized = block.attention_norm(x)
            q, k, v = F.linear(normalized, block.attention.in_proj_weight,
                               block.attention.in_proj_bias).chunk(3, dim=-1)
            q, k, v = [t.reshape(batch, length, heads, width).transpose(1, 2) for t in (q, k, v)]
            if cache is not None:
                old_k, old_v = cache[index]
                expected = (batch, heads, offset, width)
                if old_k.shape != expected or old_v.shape != expected:
                    raise ValueError("Inconsistent KV cache shape")
                k, v = torch.cat((old_k, k), dim=2), torch.cat((old_v, v), dim=2)
            attended = F.scaled_dot_product_attention(q, k, v, dropout_p=0.0,
                                                      is_causal=cache is None)
            attended = attended.transpose(1, 2).contiguous().reshape(batch, length, -1)
            x = x + block.attention.out_proj(attended)
            x = x + block.feedforward(block.feedforward_norm(x))
            updated.append((k, v))
        return self.output(self.norm(x)), updated
