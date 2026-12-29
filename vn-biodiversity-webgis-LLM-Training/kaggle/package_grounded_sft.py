"""Verify and package the grounded Assistant recipe without loading the model."""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT/'src'))

from stac_bot.dataset import sha
from stac_bot.catalog_sft import KIND as CATALOG_KIND, PARTITIONS, audit_splits
from stac_bot.evidence_facts import prepare_contrast, source_fact
from stac_bot.grounding_data import KIND as GROUNDING_KIND, PARTS as GROUNDING_PARTS, audit_splits as audit_grounding
from stac_bot.grounded_sft import KIND, PARENT, row_keys
from stac_bot.sft_data import verify, write_jsonl
from stac_bot.sft_run import CATALOG_BUNDLE, GROUNDED_BUNDLE, GROUNDING_BUNDLE
from stac_bot.sft_training import generation_validation
from stac_bot.train import encode_sft, reviewed_sft_splits, rows, sft_prompt, validate_sft


def upgrade_swaps(dataset, target, tokenizer):
    """Rebuild fact-span labels from the paired evidence in an existing frozen split."""
    manifest = verify(dataset)
    if manifest.get('kind') != GROUNDING_KIND or manifest['inputs']['tokenizer'] != sha(tokenizer):
        raise ValueError('Grounding snapshot or tokenizer mismatch')
    splits = {part: list(rows(dataset/f'{part}.jsonl')) for part in GROUNDING_PARTS}
    audit_grounding(splits)
    pairs = defaultdict(list)
    for records in splits.values():
        for row in records:
            if row.get('pair_id'):
                pairs[row['pair_id']].append(row)
    for first, second in pairs.values():
        for row, other in ((first, second), (second, first)):
            row['contrast_fact'] = {'value': source_fact(row), 'alternative': source_fact(other)}
    audit_grounding(splits)
    for suite, part in (('evaluation', 'validation'), ('final-evaluation', 'test')):
        upgraded = {row['example_id']: row for row in splits[part]}
        splits[suite] = [{**row, 'contrast_fact': upgraded[row['example_id']]['contrast_fact']}
                         if row.get('pair_id') else row for row in rows(dataset/f'{suite}.jsonl')]
    for part, records in splits.items():
        write_jsonl(target/f'{part}.jsonl', records)
    manifest['inputs']['upgraded_from'] = sha(dataset/'manifest.json')
    code = manifest['inputs']['code']
    if code.get('model.py') != sha(PROJECT/'src/stac_bot/model.py'):
        raise ValueError('Model architecture differs from the frozen snapshot')
    for name in (*code, 'evidence_facts.py', 'quality.py'):
        code[name] = sha(PROJECT/'src/stac_bot'/name)
    manifest['files_sha256'] = {f'{part}.jsonl': sha(target/f'{part}.jsonl') for part in splits}
    (target/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')


def package(dataset, output, parent, tokenizer, *, evidence_reader=False):
    from tokenizers import Tokenizer

    if output.exists():
        raise FileExistsError('Choose a new ZIP path')
    manifest=verify(dataset)
    catalog=manifest.get('kind')==CATALOG_KIND
    strict=manifest.get('kind')==GROUNDING_KIND
    if evidence_reader and not strict:
        raise ValueError('Evidence Reader needs a grounding dataset with frozen evaluation splits')
    if (manifest.get('kind') not in {KIND,CATALOG_KIND,GROUNDING_KIND} or not manifest.get('training_ready')
            or manifest['intended_parent_checkpoint_sha256']!=PARENT or sha(parent)!=PARENT
            or sha(tokenizer)!=manifest['inputs']['tokenizer']):
        raise ValueError('Dataset/tokenizer/parent lineage differs')
    for name, fingerprint in manifest['inputs']['code'].items():
        if sha(PROJECT/'src/stac_bot'/name)!=fingerprint:
            raise ValueError('Dataset builder or runtime prompt changed: '+name)
    train, validation=reviewed_sft_splits(dataset/'train.jsonl',dataset/'validation.jsonl')
    selection, _=generation_validation(validation,manifest['training_policy']['generation_validation_limit'])
    if [row for _,row in selection]!=list(rows(dataset/'evaluation.jsonl')):
        raise ValueError('Frozen generation validation changed')
    reserved=[] if strict else list(rows(dataset/'postselection.jsonl'))
    if catalog or strict:
        splits={p:list(rows(dataset/(p+'.jsonl'))) for p in (GROUNDING_PARTS if strict else PARTITIONS)}
        (audit_grounding if strict else audit_splits)(splits)
        final, _=generation_validation(splits['test'],144 if strict else 96)
        if [row for _,row in final]!=list(rows(dataset/'final-evaluation.jsonl')):
            raise ValueError('Frozen final evaluation changed')
    elif len(reserved)!=7 or len({row['case_id'] for row in reserved})!=7:
        raise ValueError('Expected exactly seven distinct reserved cases')
    reserved_keys={key for row in reserved for key in row_keys(row)}
    if any(reserved_keys.intersection(row_keys(row)) for row in train+validation):
        raise ValueError('Reserved case leakage')
    tok=Tokenizer.from_file(str(tokenizer))
    held_out = list(rows(dataset/'final-evaluation.jsonl')) if catalog or strict else []
    budget = manifest['training_policy']['generation_budget']
    for row in [row for _, row in selection] + held_out + reserved:
        validate_sft(row)
        if len(tok.encode(sft_prompt(row)).ids) + budget > 512:
            raise ValueError(f"Held-out prompt exceeds the generation context: {row['example_id']}")
    for row in train+validation+reserved+held_out:
        encoded=encode_sft(row,tok,512)
        if strict and row.get('contrast_answer'):
            if not row.get('contrast_fact'):
                raise ValueError('Rebuild retired first-token swaps before running on GPU')
            if len(prepare_contrast(encoded,row,tok).negative_ids)>512:
                raise ValueError('Swapped fact exceeds the native context')
    sources={path.relative_to(PROJECT).as_posix():path for path in (PROJECT/'src/stac_bot').glob('*.py')}
    names=('train.jsonl','validation.jsonl','evaluation.jsonl','manifest.json')
    if not strict:
        names+=('postselection.jsonl',)
    if catalog or strict:
        names+=('final-evaluation.jsonl',)
    if evidence_reader:
        # The reader verifies the dataset manifest, which also binds the full test partition.
        names+=('test.jsonl',)
    for name in names:
        sources['sft/'+name]=dataset/name
    sources.update({'tokenizer.json':tokenizer,'parent.pt':parent,
                    'kaggle_grounded.py':PROJECT/'kaggle/kaggle_grounded.py'})
    if any(path.is_symlink() for path in sources.values()):
        raise ValueError('Symlinks are not bundle members')
    bundle={'kind':GROUNDING_BUNDLE if strict else CATALOG_BUNDLE if catalog else GROUNDED_BUNDLE,
            'files_sha256':{name:sha(path) for name,path in sources.items()},
            'parent_sha256':PARENT,'training_policy':manifest['training_policy'],
            'train_examples':len(train),'validation_examples':len(validation),'reserved_cases':len(reserved)}
    if evidence_reader:
        bundle['entrypoint'] = 'stac_bot.train_evidence_reader'
    output.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile(dir=output.parent,suffix='.tmp',delete=False) as temp:
        staged=Path(temp.name)
    try:
        with ZipFile(staged,'w',ZIP_DEFLATED) as archive:
            for name,path in sorted(sources.items()):
                archive.write(path,arcname=name)
            archive.writestr('bundle.json',json.dumps(bundle,ensure_ascii=False,indent=2))
        with ZipFile(staged) as archive:
            if archive.testzip() or any('\\' in name for name in archive.namelist()):
                raise ValueError('Invalid ZIP')
        os.link(staged,output)
    finally:
        staged.unlink(missing_ok=True)
    return {'status':'packaged','output':str(output),'train_examples':len(train),
            'validation_examples':len(validation),'reserved_cases':len(reserved),'parent_sha256':PARENT}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path,default=Path('datasets/stac-grounded-sft-v1'))
    parser.add_argument('--tokenizer',type=Path,default=PROJECT/'artifacts/tokenizers/stac-tokenizer-v1.json')
    parser.add_argument('--parent',type=Path,default=PROJECT/'artifacts/releases/stac-native-sft-v1-local/model.pt')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--upgrade-swaps',action='store_true')
    parser.add_argument('--evidence-reader', action='store_true', help='Bundle the Evidence Reader training recipe')
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:
        parser.error('--execute required')
    if args.upgrade_swaps:
        with TemporaryDirectory() as temp:
            target = Path(temp)
            upgrade_swaps(args.dataset, target, args.tokenizer)
            result = package(target, args.output, args.parent, args.tokenizer, evidence_reader=args.evidence_reader)
    else:
        result = package(args.dataset,args.output,args.parent,args.tokenizer, evidence_reader=args.evidence_reader)
    print(json.dumps(result,indent=2))
