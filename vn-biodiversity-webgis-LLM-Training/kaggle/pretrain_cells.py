# %% Cell 1: kiểm tra GPU, phụ thuộc, ZIP hoặc thư mục input và corpus
from pathlib import Path, PurePosixPath
import hashlib, importlib.util, os, shutil, stat, subprocess, sys, tempfile, zipfile

import torch
if not torch.cuda.is_available():
    raise RuntimeError('Chọn GPU trong Kaggle Settings trước khi chạy.')

missing=[]
for module, requirement in [('tokenizers','tokenizers>=0.20,<1'),('psycopg','psycopg[binary]>=3.2,<4')]:
    if importlib.util.find_spec(module) is None:
        missing.append(requirement)
if missing:
    subprocess.check_call([sys.executable,'-m','pip','install',*missing])
importlib.invalidate_caches()

def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def discover(root):
    sources=list(root.rglob('stac_bot/__main__.py'))
    corpora=[p.parent for p in root.rglob('manifest.json') if p.parent.name=='stac-corpus-v1']
    tokens=list(root.rglob('stac-tokenizer-v1.json'))
    if len(sources)==len(corpora)==len(tokens)==1:
        return sources[0].parent.parent,corpora[0],tokens[0]
    return None

def unpack_checked(archive,stage):
    with zipfile.ZipFile(archive) as z:
        members=z.infolist()
        if len(members)>10000 or sum(i.file_size for i in members)>8*1024**3:
            raise ValueError('ZIP vượt giới hạn kiểm tra.')
        seen=set()
        for item in members:
            name=item.filename.replace('\\','/')
            path=PurePosixPath(name)
            if not name or path.is_absolute() or '..' in path.parts or ':' in name or stat.S_ISLNK(item.external_attr>>16):
                raise ValueError('ZIP chứa đường dẫn không an toàn.')
            target=stage.joinpath(*path.parts)
            if target in seen:raise ValueError('ZIP có đường dẫn trùng.')
            seen.add(target)
            if item.is_dir():target.mkdir(parents=True,exist_ok=True);continue
            target.parent.mkdir(parents=True,exist_ok=True)
            with z.open(item) as src,target.open('xb') as dst:shutil.copyfileobj(src,dst)

input_root=Path('/kaggle/input')
found=discover(input_root)
if found is None:
    archives=list(input_root.rglob('stac-pretrain-input-v1.zip'))
    if len(archives)!=1:
        raise RuntimeError('Cần đúng một ZIP stac-pretrain-input-v1.zip hoặc một bộ input đã giải nén.')
    archive=archives[0]
    extracted=Path('/kaggle/working/stac-pretrain-input-v1')
    marker=extracted/'.input-zip-sha256'
    expected=digest(archive)
    if extracted.exists():
        if not marker.is_file() or marker.read_text().strip()!=expected:
            raise RuntimeError('Thư mục input cũ khác ZIP; hãy chọn phiên Kaggle mới hoặc đổi input.')
    else:
        with tempfile.TemporaryDirectory(prefix='stac-unpack-',dir='/kaggle/working') as tmp:
            stage=Path(tmp)/'input';stage.mkdir()
            unpack_checked(archive,stage)
            (stage/'.input-zip-sha256').write_text(expected)
            os.replace(stage,extracted)
    found=discover(extracted)
if found is None:
    raise RuntimeError('Không tìm được đúng một source, corpus và tokenizer; kiểm tra input.')
source_dir,corpus_dir,tokenizer_path=found
sys.path.insert(0,str(source_dir))
from stac_bot.train import verify_dataset
from tokenizers import Tokenizer
manifest=verify_dataset(corpus_dir)
tokenizer=Tokenizer.from_file(str(tokenizer_path))
if any(tokenizer.token_to_id(t) is None for t in ('<pad>','<unk>','<eos>')):
    raise ValueError('Tokenizer thiếu special token.')
print('GPU:',torch.cuda.get_device_name(0),'Torch:',torch.__version__)
print('Corpus:',corpus_dir,'Số đoạn:',manifest['counts'])
print('Tokenizer SHA256:',digest(tokenizer_path))
print('Model code SHA256:',digest(source_dir/'stac_bot/model.py'))
print('Train code SHA256:',digest(source_dir/'stac_bot/train.py'))

# %% Cell 2: pretraining, resume và đánh giá validation sau train
output_dir=Path('/kaggle/working/stac-pretrain-v1')
RESTORE_DIR=None  # Phiên mới: đường dẫn input đã giải nén chứa latest.pt và best.pt
if RESTORE_DIR:
    previous=Path(RESTORE_DIR)
    if output_dir.exists():raise RuntimeError('Output đã tồn tại; không ghi đè checkpoint.')
    if not all((previous/name).is_file() for name in ('latest.pt','best.pt')):
        raise RuntimeError('RESTORE_DIR phải chứa cả latest.pt và best.pt.')
    output_dir.mkdir(parents=True)
    for name in ('latest.pt','best.pt'):shutil.copy2(previous/name,output_dir/name)
command=[sys.executable,'-u','-m','stac_bot','pretrain',
         '--dataset',str(corpus_dir),'--tokenizer',str(tokenizer_path),
         '--output',str(output_dir),'--steps','1000','--batch-size','4',
         '--eval-every','100','--device','cuda','--execute']
if (output_dir/'latest.pt').is_file():command.append('--resume')
environment=os.environ.copy()
environment['PYTHONPATH']=str(source_dir)
subprocess.run(command,env=environment,check=True)
import json
from stac_bot.train import evaluate_pretraining
evaluation=evaluate_pretraining(corpus_dir,tokenizer_path,output_dir/'best.pt',device='cuda',batch_size=4)
(output_dir/'pretrain-validation.json').write_text(json.dumps(evaluation,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(evaluation,ensure_ascii=False,indent=2))

# %% Cell 3: tự đóng gói kết quả sau khi cell 2 chạy xong
from IPython.display import FileLink, display
if not (output_dir/'latest.pt').is_file() or not (output_dir/'best.pt').is_file():
    raise RuntimeError('Chưa có đủ checkpoint latest.pt và best.pt.')
result=shutil.make_archive('/kaggle/working/STAC_BOT-pretrain-v1-result','zip',root_dir=output_dir)
print('Tải kết quả:',result)
display(FileLink(result))
