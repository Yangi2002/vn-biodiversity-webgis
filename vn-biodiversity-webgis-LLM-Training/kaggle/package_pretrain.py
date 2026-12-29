"""Build a Kaggle-compatible pretraining ZIP with POSIX member names."""
import argparse
import os
import tempfile
import zipfile
from pathlib import Path, PurePosixPath


def package(project, output):
    project=Path(project).resolve();output=Path(output).resolve()
    if output.exists():raise FileExistsError('ZIP output already exists; choose a new path')
    source=project/'src'/'stac_bot'
    corpus=project/'datasets'/'stac-corpus-v1'
    tokenizer=project/'artifacts'/'tokenizers'/'stac-tokenizer-v1.json'
    if not (source/'__main__.py').is_file():raise FileNotFoundError('Missing STAC source')
    # Import validation code from the same project being packaged.
    import sys
    sys.path.insert(0,str(project/'src'))
    from stac_bot.train import verify_dataset
    verify_dataset(corpus)
    if not tokenizer.is_file():raise FileNotFoundError('Missing tokenizer')
    from tokenizers import Tokenizer
    tok=Tokenizer.from_file(str(tokenizer))
    if any(tok.token_to_id(t) is None for t in ('<pad>','<unk>','<eos>')):
        raise ValueError('Tokenizer missing required tokens')
    files=[]
    for p in sorted(source.rglob('*.py')):
        if '__pycache__' in p.parts:continue
        if p.is_symlink():raise ValueError('Source cannot contain symlinks')
        files.append((p,PurePosixPath('src/stac_bot')/PurePosixPath(p.relative_to(source).as_posix())))
    for name in ('manifest.json','train.jsonl','validation.jsonl','test.jsonl'):
        files.append((corpus/name,PurePosixPath('stac-corpus-v1')/name))
    files.append((tokenizer,PurePosixPath('stac-tokenizer-v1.json')))
    if any(p.is_symlink() for p,_ in files):raise ValueError('Input cannot contain symlinks')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='.stac-',suffix='.tmp',dir=output.parent,delete=False) as handle:
        tmp=Path(handle.name)
    try:
        with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,allowZip64=True) as archive:
            for path,name in files:archive.write(path,arcname=name.as_posix())
        with zipfile.ZipFile(tmp) as archive:
            bad=archive.testzip()
            if bad or any('\\' in name or name.startswith('/') or '..' in PurePosixPath(name).parts for name in archive.namelist()):
                raise ValueError('Invalid ZIP member or checksum')
        # Exclusive creation avoids overwriting a result created concurrently.
        with output.open('xb') as target,tmp.open('rb') as source_file:
            import shutil
            shutil.copyfileobj(source_file,target)
    except Exception:
        # If writing output failed, do not leave a partial ZIP from this process.
        if 'target' in locals() and output.exists():output.unlink()
        raise
    finally:
        tmp.unlink(missing_ok=True)
    return {'status':'packaged','output':str(output),'members':len(files),'separator':'/'}


def main():
    import json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',default='.')
    parser.add_argument('--output',required=True)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:parser.error('Packaging requires --execute')
    print(json.dumps(package(args.project,args.output),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
