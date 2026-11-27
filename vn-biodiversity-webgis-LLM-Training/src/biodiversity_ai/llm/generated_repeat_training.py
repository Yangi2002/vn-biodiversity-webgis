"""Bounded TRAIN-only free-running negatives; generated text is never a gold label."""

from collections import Counter

from biodiversity_ai.llm.evidence_policy import repetition_detected
from biodiversity_ai.llm.instruction_data import render_prompt
from biodiversity_ai.llm.source_context import input_view


def repeated_candidates(generated, gold, size=4, maximum=8):
    """Penalize third+ occurrences, while preserving repetitions authored in gold."""
    authored = Counter(tuple(gold[i:i + size]) for i in range(len(gold) - size + 1))
    observed, negatives = Counter(), []
    for end in range(size - 1, len(generated)):
        gram = tuple(generated[end - size + 1:end + 1])
        observed[gram] += 1
        if observed[gram] > max(2, authored[gram]):
            negatives.append((end, generated[end]))
            if len(negatives) >= maximum:
                break
    return negatives


def generated_repeat_loss(model, tokenizer, row, max_new_tokens=96):
    """Generate without controls, then backprop only against observed repeat tokens.

    The free-running prefix is used in the differentiable replay. It is never
    replaced by the reference prefix, and no generated answer becomes an SFT
    target. No optimizer step is performed here.
    """
    import torch
    if row.get("partition") != "train" or row.get("training_permitted") is not True:
        raise ValueError("Generated repetition negatives must come from permitted TRAIN only")
    if not 1 <= max_new_tokens <= 96:
        raise ValueError("Bound the train-only rollout to at most 96 tokens")
    prefix = tokenizer.encode(render_prompt(input_view(row)), add_special_tokens=False).ids
    gold = tokenizer.encode(" " + row["approved_answer"].strip(), add_special_tokens=False).ids
    eos = tokenizer.token_to_id("<eos>")
    if not prefix or eos is None:
        raise ValueError("Nonempty prompt and EOS required")
    device = next(model.parameters()).device
    room = model.config.context_length - len(prefix)
    was_training, generated, cache = model.training, [], None
    reason = "token_limit" if room > 0 else "prompt_exceeds_context"
    model.eval()
    try:
        with torch.inference_mode():
            for index in range(min(max_new_tokens, max(0, room))):
                x = torch.tensor([prefix if index == 0 else [generated[-1]]], device=device)
                logits, cache = model.forward_cached(x, cache)
                if not torch.isfinite(logits[:, -1]).all():
                    raise ValueError("Non-finite train rollout logits")
                token = int(logits[0, -1].argmax())
                generated.append(token)
                if token == eos:
                    reason = "eos"
                    break
    finally:
        model.train(was_training)
    negatives = [(position, token) for position, token in repeated_candidates(generated, gold) if token != eos]
    text = tokenizer.decode(generated, skip_special_tokens=True)
    audit = {"example_id": row["example_id"], "partition": "train", "generated_answer": text,
             "generated_tokens": len(generated), "finish_reason": reason,
             "repetition_detected": repetition_detected(text), "repeat_candidates": len(negatives),
             "negative_positions": [position for position, _ in negatives],
             "negative_token_ids": [token for _, token in negatives],
             "generated_text_is_positive_target": False, "source": "current_model_raw_train_rollout"}
    if not negatives:
        return None, audit
    sequence = prefix + generated[:-1]
    x = torch.tensor([sequence], device=device)
    logits, _ = model(x)
    # Token j is predicted at len(prefix)-1+j, matching encode_example's shift.
    positions = [len(prefix) - 1 + j for j, _ in negatives]
    tokens = torch.tensor([token for _, token in negatives], device=device)
    probabilities = logits[0, positions].float().log_softmax(-1).gather(1, tokens[:, None]).squeeze(1).exp()
    loss = -torch.log1p(-probabilities.clamp(max=1 - 1e-6)).mean()
    return loss, audit
