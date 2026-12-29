"""Bounded CPU fine-tuning diagnostic for scientific-name reading and descriptions."""
import argparse
import json
from collections import Counter
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))

from stac_bot.dataset import sha
from stac_bot.paragraph_data import PARENT, digest, verify
from stac_bot.quality import SFTPolicy
from stac_bot.sft_data import write_jsonl
from stac_bot.train import rows, select_validation, fine_tune


def identity_example(description):
    evidence = description['evidence'][0]
    identity = evidence['identity_fields']
    row = {
        **{key: description[key] for key in ('entity_id', 'partition', 'approved', 'human_reviewed',
                                             'reviewer', 'review_method', 'source_verified', 'should_abstain')},
        'kind': 'species_identity',
        'question': f"Tên khoa học của {identity['common_name']} là gì?",
        'answer': f"Tên khoa học là {identity['scientific_name']}. [1]",
        'evidence': [evidence],
        'derived_from': description['example_id'],
    }
    row['example_id'] = 'identity:' + digest(row)
    row['source_review'] = {'example_id': row['example_id'], 'audit_sha256': digest({
        'parent_source_review': description['source_review'],
        'identity_fields': identity,
        'example_id': row['example_id'],
    })}
    return row


def pilot_rows(dataset, partition, descriptions, replay):
    original = list(rows(dataset / f'{partition}.jsonl'))
    paragraphs = sorted((r for r in original if r.get('prompt_style') == 'species_description_v2'), key=digest)[:descriptions]
    selected, _ = select_validation(
        ({**r, 'source_table': r['kind']} for r in original if r['kind'] != 'paragraph_description'),
        limit=replay,
    )
    return paragraphs + [identity_example(r) for r in paragraphs] + [row for _, row in selected]


def main():
    import torch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    if not args.execute:
        parser.error('--execute required')
    torch.set_num_threads(4)
    dataset = PROJECT / 'datasets/stac-paragraph-sft-v2'
    release = PROJECT / 'artifacts/releases/stac-native-sft-v1-local'
    parent, tokenizer = release / 'model.pt', release / 'tokenizer.json'
    if sha(parent) != PARENT:
        raise ValueError('Start from the retained SFT checkpoint')
    verify(dataset, tokenizer)
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    for part, count, replay in [('train', 48, 32), ('validation', 12, 16)]:
        examples = pilot_rows(dataset, part, count, replay)
        path = out / f'{part}.jsonl'
        if path.exists():
            if list(rows(path)) != examples:
                raise ValueError('Pilot data differs from the previous run')
        else:
            write_jsonl(path, examples)
        print(part, dict(Counter(row['kind'] for row in examples)), flush=True)
    policy = SFTPolicy(learning_rate=1e-5, gradient_accumulation=2, max_epochs=1,
                       eval_every=8, patience=3, generation_budget=192, generation_validation_limit=16)
    result = fine_tune(out / 'train.jsonl', out / 'validation.jsonl', tokenizer, parent, out / 'sft',
                       steps=32, batch_size=2, device='cpu', policy=policy,
                       resume=(out / 'sft/latest.pt').exists())
    result['scope'] = 'Small CPU diagnostic. Local release selection requires the full validation gate.'
    (out / 'summary.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
