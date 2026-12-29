# %% Cell 1
from pathlib import Path,PurePosixPath
import hashlib,importlib.util,json,os,shutil,stat,subprocess,sys,tempfile,zipfile
INPUT=Path('/kaggle/input');WORK=Path('/kaggle/working')

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1048576),b''):h.update(b)
    return h.hexdigest()

def find(root):
    found=[]
    for p in root.rglob('manifest.json'):
        try:
            if json.loads(p.read_text(encoding='utf-8')).get('kind')=='stac-research-evaluation-v1':found.append(p.parent)
        except (ValueError,OSError):pass
    return found

found=find(INPUT)
if not found:
    archives=[]
    for p in INPUT.rglob('*.zip'):
        try:
            with zipfile.ZipFile(p) as z:
                for i in z.infolist():
                    if i.filename.replace('\\','/').endswith('manifest.json') and i.file_size<2_000_000:
                        if json.loads(z.read(i)).get('kind')=='stac-research-evaluation-v1':archives.append(p);break
        except (ValueError,zipfile.BadZipFile):pass
    if len(archives)!=1:raise RuntimeError('Attach đúng bộ evaluation mới, không phải input train/SFT.')
    archive=archives[0];fingerprint=sha(archive);extracted=WORK/('stac-eval-input-'+fingerprint[:12])
    if not extracted.exists():
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            stage=Path(tmp)/'input';stage.mkdir()
            with zipfile.ZipFile(archive) as z:
                items=z.infolist()
                if len(items)>10000 or sum(i.file_size for i in items)>8*1024**3:raise ValueError('ZIP quá lớn.')
                seen=set()
                for i in items:
                    name=i.filename.replace('\\','/');p=PurePosixPath(name)
                    if not name or p.is_absolute() or '..' in p.parts or ':' in name or stat.S_ISLNK(i.external_attr>>16):raise ValueError('ZIP không an toàn.')
                    target=stage.joinpath(*p.parts)
                    if target in seen:raise ValueError('ZIP trùng đường dẫn.')
                    seen.add(target)
                    if i.is_dir():target.mkdir(parents=True,exist_ok=True);continue
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with z.open(i) as src,target.open('xb') as dst:shutil.copyfileobj(src,dst)
            (stage/'.complete').write_text(fingerprint);os.replace(stage,extracted)
    if not (extracted/'.complete').is_file() or (extracted/'.complete').read_text()!=fingerprint:raise RuntimeError('Input giải nén lỗi.')
    found=find(extracted)
if len(found)!=1:raise RuntimeError('Cần đúng một bộ evaluation.')
bundle=found[0];manifest=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
if sha(bundle/'suite.jsonl')!=manifest['suite_sha256']:raise ValueError('Sai hash suite.')
expected={'baseline':manifest['parent_sha256'],'candidate':manifest['candidate_sha256']}
checkpoints={}
for label,digest in expected.items():
    target=WORK/('stac-eval-'+label+'.pt')
    if target.exists() and sha(target)!=digest:raise ValueError('Checkpoint working không khớp.')
    if not target.exists():
        for p in INPUT.rglob('*.pt'):
            if sha(p)==digest:shutil.copy2(p,target);break
    if not target.exists():
        for archive in INPUT.rglob('*.zip'):
            try:
                with zipfile.ZipFile(archive) as z:
                    for i in z.infolist():
                        if i.filename.replace('\\','/').split('/')[-1] not in {'best.pt','parent-2000.pt'} or i.file_size>1024**3:continue
                        tmp=target.with_suffix('.tmp')
                        try:
                            with z.open(i) as src,tmp.open('wb') as dst:shutil.copyfileobj(src,dst)
                            if sha(tmp)==digest:os.replace(tmp,target);break
                        finally:tmp.unlink(missing_ok=True)
            except zipfile.BadZipFile:pass
            if target.exists():break
    if not target.exists():raise RuntimeError('Attach STAC_BOT-sft-v1-result.zip có cả parent-2000.pt và sft/best.pt.')
    checkpoints[label]=target
missing=[r for m,r in [('tokenizers','tokenizers>=0.20,<1'),('psycopg','psycopg[binary]>=3.2,<4')] if importlib.util.find_spec(m) is None]
if missing:subprocess.run([sys.executable,'-m','pip','install',*missing],check=True)
environment=os.environ.copy();environment['PYTHONPATH']=str(bundle/'src')
subprocess.run([sys.executable,'-c','import torch; assert torch.cuda.is_available(), "Select GPU"; print(torch.__version__,torch.cuda.get_device_name(0))'],env=environment,check=True)
print('Input:',bundle,'Cases:',manifest['cases'],'Modes:',manifest['modes'])

# %% Cell 2
SCOPE='all'
RESTORE_DIR=None
output_dir=WORK/('stac-ai03-ai05-'+SCOPE)
if RESTORE_DIR:
    old=Path(RESTORE_DIR)
    if output_dir.exists():raise RuntimeError('Để RESTORE_DIR=None để resume tại chỗ.')
    if not old.is_dir() or any(p.is_symlink() for p in old.rglob('*')):raise RuntimeError('Thư mục khôi phục không hợp lệ.')
    shutil.copytree(old,output_dir)
for label in ('baseline','candidate'):
    scope='validation' if label=='baseline' and SCOPE=='all' else SCOPE
    command=[sys.executable,'-u','-m','stac_bot.research_eval','evaluate','--bundle',str(bundle),
             '--checkpoint',str(checkpoints[label]),'--label',label,'--scope',scope,
             '--output',str(output_dir),'--resume','--execute']
    subprocess.run(command,env=environment,check=True)
shutil.copy2(bundle/'retrieval-summary.json',output_dir/'retrieval-summary.json')
print((output_dir/'comparison.json').read_text(encoding='utf-8'))

# %% Cell 3
from IPython.display import FileLink,display
if not (output_dir/'comparison.json').is_file():raise RuntimeError('Chưa đánh giá xong; chạy lại Cell 2 để resume.')
archive=shutil.make_archive('/kaggle/working/STAC_BOT-ai03-ai05-eval-v1-result','zip',root_dir=output_dir)
display(FileLink(archive))
