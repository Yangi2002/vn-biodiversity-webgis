"""Helpers for three Kaggle cells, bundled with the verified recipe."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

PIN = 'd4548e0a1a985cf606aab4fecf9e677193dae7009211a8a240847791ba49f747'
INPUT = Path('/kaggle/input')
WORK = Path('/kaggle/working')
OUTPUT = WORK/'stac-grounded-sft-v1'
KIND = 'stac-grounded-assistant-kaggle-v1'
RUN = 'stac-grounded-assistant-run-v1'
CATALOG_KIND = 'stac-catalog-kaggle-v1'
CATALOG_RUN = 'stac-catalog-run-v1'
GROUNDING_KIND = 'stac-grounding-80-kaggle-v1'
GROUNDING_RUN = 'stac-grounding-80-run-v1'
RUN_NAMES = {KIND:'stac-grounded-sft-v1',CATALOG_KIND:'stac-catalog-sft-v1',
             GROUNDING_KIND:'stac-grounding-80-v1'}


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def unpack(source, target):
    with zipfile.ZipFile(source) as archive:
        members=archive.infolist()
        if sum(member.file_size for member in members)>8*1024**3:
            raise ValueError('Input ZIP too large')
        paths=set()
        for member in members:
            name=member.filename
            path=PurePosixPath(name)
            if (path.is_absolute() or not path.parts or '..' in path.parts or '\\' in name
                    or ':' in name or stat.S_ISLNK(member.external_attr>>16) or path in paths):
                raise ValueError('Invalid member in ZIP: '+name)
            paths.add(path)
        archive.extractall(target)


def check_files(root, hashes):
    for name,expected in hashes.items():
        path=(root/name).resolve()
        if not path.is_relative_to(root.resolve()) or digest(path)!=expected:
            raise ValueError('Changed recipe or output file: '+name)


def setup(source):
    global OUTPUT
    source=Path(source)
    if source.is_file():
        with zipfile.ZipFile(source) as archive:
            kind=json.loads(archive.read('bundle.json'))['kind']
        if kind not in RUN_NAMES:
            raise ValueError('Wrong bundle type')
        input_name='stac-grounded-input-v1' if kind==KIND else (
            'stac-catalog-input-v1' if kind==CATALOG_KIND else 'stac-grounding-80-input-v1')
        bundle=WORK/input_name
        fingerprint=digest(source)
        if not bundle.exists():
            with tempfile.TemporaryDirectory(dir=WORK) as temp:
                stage=Path(temp)/'input'
                unpack(source,stage)
                (stage/'.source-sha256').write_text(fingerprint)
                stage.rename(bundle)
        elif not (bundle/'.source-sha256').is_file() or (bundle/'.source-sha256').read_text()!=fingerprint:
            raise ValueError('Existing extracted input belongs to a different ZIP.')
    else:
        bundle=source
    manifest=json.loads((bundle/'bundle.json').read_text(encoding='utf-8'))
    if manifest['kind'] not in RUN_NAMES or manifest['parent_sha256']!=PIN:
        raise ValueError('Wrong bundle or checkpoint')
    OUTPUT=WORK/RUN_NAMES[manifest['kind']]
    check_files(bundle,manifest['files_sha256'])
    if digest(bundle/'parent.pt')!=PIN:
        raise ValueError('Unexpected starting weights')
    if importlib.util.find_spec('tokenizers') is None:
        subprocess.run([sys.executable,'-m','pip','install','tokenizers>=0.20,<1'],check=True)
    env={**os.environ,'PYTHONPATH':str(bundle/'src')}
    subprocess.run(
        [sys.executable,'-c',
         "import torch, tokenizers; import stac_bot.sft_run, stac_bot.sft_training, stac_bot.evaluate; "
         "assert torch.cuda.is_available(), 'Select GPU in Kaggle'; print(torch.cuda.get_device_name(0))"],
        env=env,check=True,
    )
    print('Checkpoint', PIN[:12], '| train',manifest['train_examples'],'| validation',manifest['validation_examples'])
    return bundle,env


def run(bundle, env, resume_input=None):
    kind=json.loads((bundle/'bundle.json').read_text(encoding='utf-8'))['kind']
    run_kind={KIND:RUN,CATALOG_KIND:CATALOG_RUN,GROUNDING_KIND:GROUNDING_RUN}[kind]

    def matches(path):
        request=json.loads(path.read_text(encoding='utf-8'))
        return request.get('kind')==run_kind and request.get('bundle_sha256')==digest(bundle/'bundle.json')

    if resume_input and not (OUTPUT/'request.json').is_file():
        attached=Path(resume_input)
        with tempfile.TemporaryDirectory(dir=WORK) as temp:
            root=Path(temp)/'resume'
            if attached.is_file():
                unpack(attached,root)
            else:
                root=attached
            valid=[path.parent for path in root.rglob('request.json') if matches(path)]
            if len(valid)!=1 or (OUTPUT.exists() and any(OUTPUT.iterdir())):
                raise ValueError('Expected one matching resume snapshot and an empty output')
            shutil.copytree(valid[0],OUTPUT,dirs_exist_ok=True)
    subprocess.run([sys.executable,'-u','-m','stac_bot.sft_run','--bundle',str(bundle),'--parent',
                    str(bundle/'parent.pt'),'--output',str(OUTPUT),'--execute'],env=env,check=True)


def export_result():
    completion=OUTPUT/'completion.json'
    if completion.is_file():
        check_files(OUTPUT,json.loads(completion.read_text(encoding='utf-8'))['files_sha256'])
        selection=json.loads((OUTPUT/'selection.json').read_text(encoding='utf-8'))
        print(json.dumps(selection,ensure_ascii=False,indent=2))
        suffix='result'
    elif (OUTPUT/'sft/latest.pt').is_file():
        print('Saved optimizer checkpoint. This ZIP is for resume.')
        suffix='resume'
    else:
        raise RuntimeError('No optimizer checkpoint saved yet.')
    tag=OUTPUT.name.removeprefix('stac-')
    return shutil.make_archive(str(WORK/f'STAC_BOT-{tag}-{suffix}'),'zip',root_dir=OUTPUT)
