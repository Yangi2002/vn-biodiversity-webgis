# %% Cell 1
from pathlib import Path, PurePosixPath
import hashlib, importlib.util, json, os, shutil, stat, subprocess, sys, tempfile, zipfile

PIN = 'd4548e0a1a985cf606aab4fecf9e677193dae7009211a8a240847791ba49f747'
INPUTS = Path('/kaggle/input')
RESUME_INPUT = None

def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''): h.update(chunk)
    return h.hexdigest()

def unpack_checked(archive, target):
    with zipfile.ZipFile(archive) as z:
        members = z.infolist(); seen = set()
        if sum(i.file_size for i in members) > 8 * 1024**3: raise ValueError('ZIP too large')
        for i in members:
            name = i.filename.replace('\\', '/'); p = PurePosixPath(name)
            if not name or p.is_absolute() or '..' in p.parts or ':' in name or stat.S_ISLNK(i.external_attr >> 16):
                raise ValueError('Unsafe ZIP path')
            dest = target.joinpath(*p.parts)
            if dest in seen: raise ValueError('Duplicate ZIP path')
            seen.add(dest)
        for i in members:
            dest = target.joinpath(*PurePosixPath(i.filename.replace('\\', '/')).parts)
            if i.is_dir(): dest.mkdir(parents=True, exist_ok=True); continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, dest.open('xb') as dst: shutil.copyfileobj(src, dst)

def find_bundles(base):
    found = []
    for p in base.rglob('bundle.json'):
        try:
            if json.loads(p.read_text(encoding='utf-8')).get('kind') == 'stac-paragraph-sft-kaggle-v2': found.append(p.parent)
        except (ValueError, OSError): pass
    return found

roots = find_bundles(INPUTS)
if not roots:
    archives = list(INPUTS.rglob('stac-paragraph-sft-v2.zip'))
    if len(archives) != 1: raise RuntimeError('Attach one stac-paragraph-sft-v2.zip or its extracted contents.')
    extracted = Path('/kaggle/working/stac-paragraph-input-v2')
    marker = extracted / '.input-sha256'
    if extracted.exists():
        if not marker.is_file() or marker.read_text() != digest(archives[0]): raise RuntimeError('Extracted input differs.')
    else:
        with tempfile.TemporaryDirectory(dir='/kaggle/working') as temp:
            stage = Path(temp) / 'input'; stage.mkdir(); unpack_checked(archives[0], stage)
            (stage / '.input-sha256').write_text(digest(archives[0])); os.replace(stage, extracted)
    roots = find_bundles(extracted)
if len(roots) != 1: raise RuntimeError('Keep exactly one paragraph SFT bundle attached.')
bundle = roots[0]; info = json.loads((bundle / 'bundle.json').read_text())
if info.get('prompt_style') != 'species_description_v2': raise ValueError('Expected verified v2 prompt.')
if info['parent_sha256'] != PIN: raise ValueError('Wrong starting SFT checkpoint.')
for name, expected in info['files_sha256'].items():
    p = (bundle / name).resolve()
    if not p.is_relative_to(bundle.resolve()) or digest(p) != expected: raise ValueError('Changed bundle file: ' + name)
parent = bundle / 'parent.pt'
if digest(parent) != PIN: raise ValueError('Parent SHA256 mismatch.')
requirements = [req for name, req in [('tokenizers', 'tokenizers>=0.20,<1'), ('psycopg', 'psycopg[binary]>=3.2,<4')]
                if importlib.util.find_spec(name) is None]
if requirements: subprocess.check_call([sys.executable, '-m', 'pip', 'install', *requirements])
environment = os.environ.copy(); environment['PYTHONPATH'] = str(bundle / 'src')
subprocess.run([sys.executable, '-c', "import torch,stac_bot.sft_run; assert torch.cuda.is_available(), 'Select GPU'; print('GPU:',torch.cuda.get_device_name(0))"], env=environment, check=True)
output_dir = Path('/kaggle/working/stac-paragraph-sft-v2')
print('Verified SFT:', PIN[:12], '| train:', info['train_examples'], '| validation:', info['validation_examples'])

# %% Cell 2
if not (output_dir / 'request.json').exists():
    resume = Path(RESUME_INPUT) if RESUME_INPUT else None
    if resume is None:
        candidates = []
        for p in INPUTS.rglob('request.json'):
            try:
                r = json.loads(p.read_text())
                if r.get('kind') == 'stac-paragraph-sft-run-v2' and r.get('bundle_sha256') == digest(bundle / 'bundle.json'):
                    candidates.append(p.parent)
            except (ValueError, OSError): pass
        if not candidates:
            candidates = list(INPUTS.rglob('STAC_BOT-paragraph-sft-v2-result.zip')) + list(INPUTS.rglob('STAC_BOT-paragraph-sft-v2-resume.zip'))
        if len(candidates) > 1: raise RuntimeError('Set RESUME_INPUT to exactly one previous result.')
        if candidates: resume = candidates[0]
    if resume:
        with tempfile.TemporaryDirectory(dir='/kaggle/working') as temp:
            stage = Path(temp) / 'resume'
            if resume.is_file(): stage.mkdir(); unpack_checked(resume, stage)
            else: shutil.copytree(resume, stage)
            requests = []
            for p in stage.rglob('request.json'):
                r = json.loads(p.read_text())
                if r.get('kind') == 'stac-paragraph-sft-run-v2' and r.get('bundle_sha256') == digest(bundle / 'bundle.json'):
                    requests.append(p.parent)
            if len(requests) != 1: raise RuntimeError('Resume output does not match this bundle.')
            if output_dir.exists() and any(output_dir.iterdir()): raise RuntimeError('Output is nonempty and unbound.')
            shutil.copytree(requests[0], output_dir, dirs_exist_ok=True)
subprocess.run([sys.executable, '-u', '-m', 'stac_bot.sft_run', '--bundle', str(bundle),
                '--parent', str(parent), '--output', str(output_dir), '--execute'], env=environment, check=True)

# %% Cell 3
from IPython.display import FileLink, display

if (output_dir / 'completion.json').is_file():
    completion = json.loads((output_dir / 'completion.json').read_text())
    for name, expected in completion['files_sha256'].items():
        file = (output_dir / name).resolve()
        if not file.is_relative_to(output_dir.resolve()) or digest(file) != expected:
            raise ValueError('Changed output: ' + name)
    selection = json.loads((output_dir / 'selection.json').read_text())
    print(json.dumps(selection, ensure_ascii=False, indent=2))
    print('Use selected.pt. This run is complete.')
    archive_name = 'STAC_BOT-paragraph-sft-v2-result'
elif (output_dir / 'sft/latest.pt').is_file():
    print('Resume snapshot only. Export after Cell 2 has stopped.')
    archive_name = 'STAC_BOT-paragraph-sft-v2-resume'
else:
    raise RuntimeError('No saved checkpoint. Cell 2 must reach its first evaluation.')

archive = shutil.make_archive('/kaggle/working/' + archive_name, 'zip', root_dir=output_dir)
display(FileLink(archive))
