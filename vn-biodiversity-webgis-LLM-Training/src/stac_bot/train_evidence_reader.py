"""Fit and evaluate a source reader against held-out cited answers and hard negatives."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

import torch
from torch.nn import functional as F

from .dataset import sha
from .evidence_reader import EvidenceReader, VERSION, canonical_entity, load_reader, reader_features, render_selection
from .grounded_answer import validate_draft
from .grounding_gate import TARGET
from .inference import Generator
from .sft_data import verify
from .sft_run import save
from .train import reviewed_sft_splits, rows


def document_field(doc):
    return doc.get('variable_key') or doc.get('source_field') or doc['document_id'].rsplit(':', 1)[-1]


def scoped_docs(row):
    return [{**doc, 'entity_id': doc.get('entity_id') or row['entity_id']} for doc in row['evidence']]


def make_cases(records, *, seed, distractor_rows=None):
    """Add authentic distractors, including answerable questions with their sources removed."""
    rng = random.Random(seed)
    by_group = defaultdict(list)
    by_owner = defaultdict(list)
    for row in records if distractor_rows is None else distractor_rows:
        for doc in scoped_docs(row):
            by_group[doc['group']].append(doc)
            by_owner[(canonical_entity(doc['entity_id']), doc['group'])].append(doc)
    cases = []
    for row in records:
        entity = canonical_entity(row['entity_id'])
        documents = scoped_docs(row)
        gold = set(row.get('required_sources', ()))
        used_ids = {doc['document_id'] for doc in documents}
        used_text = {' '.join(doc['content'].casefold().split()) for doc in documents}
        negatives = []

        def pick(pool):
            for doc in rng.sample(pool, len(pool)):
                text = ' '.join(doc['content'].casefold().split())
                if doc['document_id'] not in used_ids and text not in used_text:
                    used_ids.add(doc['document_id'])
                    used_text.add(text)
                    negatives.append(doc)
                    return

        for group in dict.fromkeys(doc['group'] for doc in documents):
            pick([doc for doc in by_group[group] if canonical_entity(doc['entity_id']) != entity])
        if len(documents) == 1 and documents[0]['group'] == 'species':
            field = document_field(documents[0])
            pick([doc for doc in by_owner[(entity, 'species')] if document_field(doc) != field])
        if not documents:
            pick([doc for doc in by_group['species'] if canonical_entity(doc['entity_id']) != entity])
        elif len(negatives) < 2:
            pick([doc for doc in by_group[documents[0]['group']] if canonical_entity(doc['entity_id']) != entity])
        options = documents + negatives
        rng.shuffle(options)
        cases.append({**row, 'options': options, 'gold': gold, 'condition': 'original'})
        if gold and negatives:
            cases.append({**row, 'options': [doc for doc in options if doc['document_id'] not in gold],
                          'gold': set(), 'condition': 'source_removed'})
    return cases


def label_keys(row):
    return {('entity', row['entity_id']), *(('source', key) for key in row.get('source_keys', ())),
            *(('doc', doc['document_id']) for doc in row['evidence']),
            *(('text', ' '.join(doc['content'].casefold().split())) for doc in row['evidence'])}


def sample_by_kind(records, limit, seed):
    groups = defaultdict(list)
    for row in records:
        groups[row['kind']].append(row)
    rng = random.Random(seed)
    return [row for kind in sorted(groups) for row in rng.sample(groups[kind], min(limit, len(groups[kind])))]


def featurize(generator, cases):
    with_docs = [i for i, case in enumerate(cases) if case['options']]
    requests = [(cases[i]['question'], canonical_entity(cases[i]['entity_id']), cases[i]['options'])
                for i in with_docs]
    vectors = iter(reader_features(generator, requests))
    return [next(vectors) if case['options'] else None for case in cases]


def score_cases(cases, replies, *, details=False):
    totals = Counter()
    passes = Counter()
    paired = defaultdict(list)
    predictions = []
    false_refusals = 0
    for case, reply in zip(cases, replies, strict=True):
        selected = {doc['document_id'] for doc in reply['sources']}
        expected = case['gold']
        if expected:
            group = 'grounded'
            reason = validate_draft(reply, required_sources=expected) if selected else 'false_refusal'
            false_refusals += not selected
            if reason is None and selected != expected:
                reason = 'extra_source_selected'
            axis = case['quality_axis']
            totals[axis] += 1
            passes[axis] += reason is None
            if case.get('pair_id'):
                paired[case['pair_id']].append((reason is None, reply['answer']))
        else:
            group = 'source_removed' if case['condition'] == 'source_removed' else 'reviewed_refusal'
            reason = 'unsupported_answer' if selected else None
        totals[group] += 1
        passes[group] += reason is None
        if details:
            predictions.append({'example_id': case['example_id'], 'condition': case['condition'],
                                'kind': case['kind'], 'question': case['question'], 'passed': reason is None,
                                'failure': reason, 'expected_source_ids': sorted(expected),
                                'answer': reply['answer'], 'sources': reply['sources']})
    pairs = [pair for pair in paired.values() if len(pair) == 2]
    return {'scores': {group: {'passed': passes[group], 'total': totals[group]} for group in sorted(totals)},
            'false_refusals': false_refusals, 'contrast_pairs': len(pairs),
            'contrast_pairs_passed': sum(all(ok for ok, _ in pair) and pair[0][1] != pair[1][1] for pair in pairs),
            **({'predictions': predictions} if details else {})}


@torch.inference_mode()
def evaluate(reader, cases, features, *, details=False):
    return score_cases(cases, (reader.answer_from_features(case['options'], vector)
                               for case, vector in zip(cases, features, strict=True)), details=details)


def scope_baseline(cases):
    return score_cases(cases, (render_selection([doc for doc in case['options']
                                                if canonical_entity(doc['entity_id']) == canonical_entity(case['entity_id'])])
                               for case in cases))


def validation_passed(report):
    scores = report['scores']
    required = ('grounded', 'profile', 'environment', 'external', 'source_removed', 'reviewed_refusal')
    return (all(key in scores and scores[key]['passed'] >= TARGET * scores[key]['total'] for key in required)
            and report['contrast_pairs'] > 0 and report['contrast_pairs_passed'] >= TARGET * report['contrast_pairs'])


def fit(reader, cases, features, *, seed=402, learning_rate=0.003, epochs=32):
    xs = torch.cat([vector for vector in features if vector is not None])
    labels = torch.tensor([float(doc['document_id'] in case['gold']) for case in cases for doc in case['options']])
    optimizer = torch.optim.AdamW(reader.parameters(), lr=learning_rate, weight_decay=0.01)
    weights = (1.0 - labels.mean()) / labels.mean()
    rng = torch.Generator().manual_seed(seed)
    history = []
    for _ in range(epochs):
        losses = []
        for batch in torch.randperm(len(xs), generator=rng).split(64):
            optimizer.zero_grad(set_to_none=True)
            loss = F.binary_cross_entropy_with_logits(reader(xs[batch]), labels[batch], pos_weight=weights)
            loss.backward()
            optimizer.step()
            losses.append(float(loss.detach()))
        history.append(sum(losses) / len(losses))
    return history


def tune_threshold(reader, cases, features):
    results = []
    for step in range(1, 20):
        reader.threshold = step / 20
        metrics = evaluate(reader, cases, features)['scores']
        answer = metrics['grounded']['passed'] / metrics['grounded']['total']
        missing = metrics['source_removed']['passed'] / metrics['source_removed']['total']
        results.append((min(answer, missing), answer + missing, -abs(reader.threshold - 0.5), reader.threshold))
    return max(results)[-1]


def run(dataset, parent, tokenizer, output, *, device='cpu', threads=4, final_test=False, initial_reader=None):
    if output.exists():
        raise FileExistsError('Choose a new evidence reader output directory')
    manifest = verify(dataset)
    if (manifest['intended_parent_checkpoint_sha256'] != sha(parent)
            or manifest['inputs']['tokenizer'] != sha(tokenizer)):
        raise ValueError('Evidence reader dataset lineage mismatch')
    train, validation = reviewed_sft_splits(dataset/'train.jsonl', dataset/'validation.jsonl')
    frozen = list(rows(dataset/'evaluation.jsonl'))
    reserved_keys = set().union(*(label_keys(row) for row in frozen))
    calibration_rows = [row for row in validation if not reserved_keys.intersection(label_keys(row))]
    if not calibration_rows or any(reserved_keys.intersection(label_keys(row)) for row in train):
        raise ValueError('Threshold calibration or training overlaps the held-out suite')
    selected_train = sample_by_kind(train, 34, 101)
    if initial_reader:
        # Give the warm-start candidate more labelled examples of species identification requests.
        present = {row['example_id'] for row in selected_train}
        supplemental = [row for row in train if row['kind'] == 'catalog_dac_diem_nhan_dang'
                        and row['example_id'] not in present]
        selected_train.extend(sample_by_kind(supplemental, 128, 107))
    train_cases = make_cases(selected_train, seed=101, distractor_rows=train)
    calibration = make_cases(sample_by_kind(calibration_rows, 12, 102), seed=102,
                             distractor_rows=calibration_rows)
    heldout = make_cases(frozen, seed=103)
    torch.set_num_threads(threads)
    torch.manual_seed(402)
    generator = Generator(parent, tokenizer, device)
    reader = EvidenceReader(generator.config.hidden_size)
    starting_reader = load_reader(initial_reader, generator) if initial_reader else None
    starting_digest = sha(initial_reader) if initial_reader else None
    if starting_reader:
        reader.load_state_dict(starting_reader.state_dict())
    train_vectors = featurize(generator, train_cases)
    print(f'[Train] {len(train_cases)} questions including removed-source variants', flush=True)
    history = (fit(reader, train_cases, train_vectors, learning_rate=0.0003, epochs=12)
               if starting_reader else fit(reader, train_cases, train_vectors))
    reader.eval()
    reader.threshold = tune_threshold(reader, calibration, featurize(generator, calibration))
    print(f'[Calibration] {len(calibration)} questions | threshold {reader.threshold:.2f}', flush=True)
    vectors = featurize(generator, heldout)
    output.mkdir(parents=True)
    reader_path = output/'evidence-reader.pt'
    torch.save({'kind': VERSION, 'parent_sha256': generator.checkpoint_sha256,
                'tokenizer_sha256': generator.tokenizer_sha256,
                'threshold': reader.threshold, 'model': reader.state_dict()}, reader_path)
    reloaded = load_reader(reader_path, generator)
    result = evaluate(reloaded, heldout, vectors, details=True)
    report = {'recipe': VERSION, 'answer_origin': 'evidence_reader', 'parent_weights_frozen': True,
              'dataset_manifest_sha256': sha(dataset/'manifest.json'),
              'evaluation_sha256': sha(dataset/'evaluation.jsonl'), 'checkpoint_sha256': sha(reader_path),
              'train_cases': len(train_cases), 'calibration_cases': len(calibration),
              'threshold': reader.threshold, 'train_loss': history, 'baseline_scope_only': scope_baseline(heldout),
              'heldout': result, 'locked_test_used': False}
    if starting_reader:
        report['initial_reader_sha256'] = starting_digest
        report['baseline_initial_reader'] = evaluate(starting_reader, heldout, vectors)
    save(output/'report.json', report)
    print(json.dumps({key: value for key, value in result.items() if key != 'predictions'},
                     ensure_ascii=False, indent=2), flush=True)
    if final_test and validation_passed(result):
        test_file = dataset/'final-evaluation.jsonl'
        test_rows = list(rows(test_file))
        used_keys = reserved_keys.union(*(label_keys(row) for row in (*train, *calibration_rows)))
        if any(used_keys.intersection(label_keys(row)) for row in test_rows):
            raise ValueError('Locked test overlaps data already used by the reader')
        test_cases = make_cases(test_rows, seed=104)
        test_vectors = featurize(generator, test_cases)
        test_result = evaluate(reloaded, test_cases, test_vectors, details=True)
        test_report = {'evaluation_sha256': sha(test_file), 'checkpoint_sha256': sha(reader_path),
                       'used_for_selection': False, 'baseline_scope_only': scope_baseline(test_cases),
                       'result': test_result}
        if starting_reader:
            test_report['baseline_initial_reader'] = evaluate(starting_reader, test_cases, test_vectors)
        save(output/'locked-test.json', test_report)
        report['locked_test_used'] = True
        save(output/'report.json', report)
        print('[Locked test]', json.dumps({key: value for key, value in test_result.items() if key != 'predictions'},
                                          ensure_ascii=False), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, default=Path('datasets/stac-grounding-reserve-v1'))
    parser.add_argument('--parent', type=Path, default=Path('artifacts/releases/stac-native-sft-v1-local/model.pt'))
    parser.add_argument('--tokenizer', type=Path, default=Path('artifacts/tokenizers/stac-tokenizer-v1.json'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cpu')
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--final-test', action='store_true')
    parser.add_argument('--initial-reader', type=Path, help='Warm-start a candidate from a retained reader checkpoint')
    parser.add_argument('--execute', action='store_true', required=True)
    args = parser.parse_args()
    run(args.dataset, args.parent, args.tokenizer, args.output, device=args.device, threads=args.threads,
        final_test=args.final_test, initial_reader=args.initial_reader)


if __name__ == '__main__':
    main()
