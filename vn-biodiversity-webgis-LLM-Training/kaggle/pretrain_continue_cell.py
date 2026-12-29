# Chạy sau Cell 1 của pretrain_cells.py. Cần attach ZIP kết quả 1.000 bước.
import hashlib, json, os, shutil, subprocess, sys, zipfile
from pathlib import Path

PARENT_SHA256='f1431d045c40366d5e430f66a07a8dca092140655932a0fb8693fee2443d3e17'
# Fail before training if stale notebook variables point to an old/removed input.
source_dir=Path(source_dir);corpus_dir=Path(corpus_dir);tokenizer_path=Path(tokenizer_path)
if not (source_dir/'stac_bot/__main__.py').is_file():
    raise RuntimeError('source_dir không chứa stac_bot; chạy lại Cell 1 với input hiện tại.')
if not (corpus_dir/'manifest.json').is_file() or not tokenizer_path.is_file():
    raise RuntimeError('Corpus hoặc tokenizer không còn tồn tại; chạy lại Cell 1.')
if digest(corpus_dir/'manifest.json')!='2056d5ac60a41e1bb6fb3cb789b4b486e37b48fbc68112e5b1f5668179680748':
    raise RuntimeError('Manifest không khớp checkpoint gốc.')
if digest(tokenizer_path)!='71d3e89bbf7209be288aee77ca0e1be499dba2ab81896a9290f23cd7ae6aba22':
    raise RuntimeError('Tokenizer không khớp checkpoint gốc.')
if digest(source_dir/'stac_bot/model.py')!='43ea1a97e2a35996b999d7afe8d072c90c63b95d47ab1ae93aaf04442980e095':
    raise RuntimeError('Kiến trúc model không khớp checkpoint gốc.')
if '--continue-from' not in (source_dir/'stac_bot/__main__.py').read_text(encoding='utf-8'):
    raise RuntimeError('Source cũ chưa hỗ trợ --continue-from; cần input mới.')
environment=os.environ.copy();environment['PYTHONPATH']=str(source_dir)
subprocess.run([sys.executable,'-c','import stac_bot; print("Source OK:",stac_bot.__file__)'],env=environment,check=True)
input_root=Path('/kaggle/input')
parent=Path('/kaggle/working/stac-pretrain-parent-v1.pt')
output_dir=Path('/kaggle/working/stac-pretrain-continue-v1')
archives=list(input_root.rglob('STAC_BOT-pretrain-v1-result.zip'))
if parent.exists():
    if digest(parent)!=PARENT_SHA256:raise ValueError('Parent checkpoint SHA256 không khớp.')
elif len(archives)==1:
    tmp=parent.with_suffix('.tmp')
    try:
        with zipfile.ZipFile(archives[0]) as z:
            matches=[i for i in z.infolist() if i.filename=='best.pt']
            if len(matches)!=1 or matches[0].file_size>1024**3:raise ValueError('ZIP kết quả không có best.pt hợp lệ.')
            with z.open(matches[0]) as source,tmp.open('xb') as destination:shutil.copyfileobj(source,destination)
        if digest(tmp)!=PARENT_SHA256:raise ValueError('Parent checkpoint SHA256 không khớp.')
        os.replace(tmp,parent)
    finally:tmp.unlink(missing_ok=True)
else:
    candidates=[p for p in input_root.rglob('best.pt') if digest(p)==PARENT_SHA256]
    if len(candidates)!=1:raise RuntimeError('Attach đúng kết quả pretraining cũ có best.pt khớp SHA256.')
    shutil.copy2(candidates[0],parent)

command=[sys.executable,'-u','-m','stac_bot','pretrain',
         '--dataset',str(corpus_dir),'--tokenizer',str(tokenizer_path),
         '--output',str(output_dir),'--continue-from',str(parent),
         '--steps','2000','--batch-size','4','--eval-every','100','--device','cuda','--execute']
if (output_dir/'latest.pt').is_file():command.append('--resume')
subprocess.run(command,env=environment,check=True)

# Cùng tập validation, tokenizer, phương pháp và cấu hình cho hai checkpoint.
for key in list(sys.modules):
    if key=='stac_bot' or key.startswith('stac_bot.'):del sys.modules[key]
sys.path.insert(0,str(source_dir))
from stac_bot.train import evaluate_pretraining
before=evaluate_pretraining(corpus_dir,tokenizer_path,parent,device='cuda',batch_size=4)
after=evaluate_pretraining(corpus_dir,tokenizer_path,output_dir/'best.pt',device='cuda',batch_size=4)
comparison={'baseline':before,'candidate':after,'candidate_minus_baseline_loss':after['loss']-before['loss'],
            'selected_checkpoint':'candidate' if after['loss']<before['loss'] else 'baseline',
            'selection_scope':'validation language loss only; not grounded QA quality',
            'test_used':False}
(output_dir/'pretrain-comparison.json').write_text(json.dumps(comparison,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(comparison,ensure_ascii=False,indent=2))
