"""User-invoked SFT package; no model loading or optimizer execution."""
import argparse,hashlib,json,os,tempfile,zipfile
from pathlib import Path


def package(project,output,dataset=None,parent=None):
    project=Path(project).resolve();out=Path(output).resolve()
    if out.exists():raise FileExistsError('Choose a new ZIP path')
    import sys
    sys.path.insert(0,str(project/'src'))
    from stac_bot.sft_data import verify
    from stac_bot.train import reviewed_sft_splits,encode_sft
    from stac_bot.dataset import sha
    from tokenizers import Tokenizer
    dataset=Path(dataset).resolve() if dataset else project/'datasets/stac-paragraph-sft-v1';m=verify(dataset)
    if m.get('kind')!='stac-paragraph-sft-v1' or not m.get('training_ready') or m['inputs'].get('prompt_style')!='species_description_v2':
        raise ValueError('Expected the verified paragraph v2 dataset')
    train,val=reviewed_sft_splits(dataset/'train.jsonl',dataset/'validation.jsonl')
    tokenizer=project/'artifacts/tokenizers/stac-tokenizer-v1.json'
    if sha(tokenizer)!=m['inputs']['tokenizer_sha256']:raise ValueError('Tokenizer mismatch')
    from stac_bot.paragraph_data import verify as verify_paragraphs
    verify_paragraphs(dataset,tokenizer)
    parent=Path(parent).resolve() if parent else project/'artifacts/releases/stac-native-sft-v1-local/model.pt'
    if not parent.is_file() or sha(parent)!=m['intended_parent_checkpoint_sha256']:
        raise ValueError('Expected the selected SFT checkpoint d4548e0a1a98; parent file missing or changed')
    tok=Tokenizer.from_file(str(tokenizer))
    for row in train+val:encode_sft(row,tok,512)
    from stac_bot.quality import SFTPolicy
    policy=SFTPolicy(**m['training_policy'])
    if sum(r.get('kind')=='paragraph_description' for r in train)/len(train)<policy.min_paragraph_share:
        raise ValueError('Paragraph training share is below the frozen policy')
    from stac_bot.sft_training import generation_validation
    selected,_=generation_validation(val,policy.generation_validation_limit)
    from stac_bot.train import render_prompt
    if any(len(tok.encode(render_prompt(r['question'],r['evidence'],r.get('prompt_style'))).ids)+policy.generation_budget>512 for _,r in selected):
        raise ValueError('Generation validation exceeds the 512-token context')
    evaluation=''.join(json.dumps(r,ensure_ascii=False)+'\n' for _,r in selected).encode('utf-8')
    sources=[]
    for path in sorted((project/'src/stac_bot').rglob('*.py')):
        if path.is_symlink():raise ValueError('Symlink not allowed')
        if '__pycache__' not in path.parts:sources.append((path,path.relative_to(project).as_posix()))
    sources.extend([(dataset/'train.jsonl','sft/train.jsonl'),(dataset/'validation.jsonl','sft/validation.jsonl'),
                    (dataset/'manifest.json','sft/dataset-manifest.json'),(tokenizer,'tokenizer.json'),(parent,'parent.pt'),
                    (project/'kaggle/sft_cells.py','sft_cells.py')])
    checksums={name:sha(path) for path,name in sources};checksums['sft/evaluation.jsonl']=hashlib.sha256(evaluation).hexdigest()
    manifest={'kind':'stac-paragraph-sft-kaggle-v2','files_sha256':checksums,'parent_sha256':m['intended_parent_checkpoint_sha256'],
              'train_examples':len(train),'validation_examples':len(val),'generation_evaluation_examples':len(selected),
              'test_included':False,'training_policy':m['training_policy'],'prompt_style':m['inputs']['prompt_style'],
              'selection':'paragraph token F1 and paragraph completion with numeric/citation/regression guards; validation only'}
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out.parent,suffix='.tmp',delete=False) as f:tmp=Path(f.name)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for path,name in sources:z.write(path,arcname=name)
            z.writestr('sft/evaluation.jsonl',evaluation)
            z.writestr('bundle.json',json.dumps(manifest,ensure_ascii=False,indent=2))
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None or any('\\' in name for name in z.namelist()):raise ValueError('Invalid ZIP')
        with out.open('xb') as dest,tmp.open('rb') as src:
            import shutil
            shutil.copyfileobj(src,dest)
    finally:tmp.unlink(missing_ok=True)
    return {'status':'packaged','output':str(out),**{k:v for k,v in manifest.items() if k!='files_sha256'}}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--project',default='.');p.add_argument('--dataset');p.add_argument('--parent');p.add_argument('--output',required=True);p.add_argument('--execute',action='store_true');a=p.parse_args()
    if not a.execute:p.error('--execute required')
    print(json.dumps(package(a.project,a.output,a.dataset,a.parent),ensure_ascii=False,indent=2))
