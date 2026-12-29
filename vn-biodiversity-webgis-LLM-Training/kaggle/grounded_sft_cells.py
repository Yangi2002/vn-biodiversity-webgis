# %% Cell 1
import hashlib
import json
from pathlib import Path
import types
import zipfile

files = Path('/kaggle/input')
archives = list(files.rglob('stac-grounded-sft-v1.zip'))
if len(archives) == 1:
    source = archives[0]
    with zipfile.ZipFile(source) as archive:
        manifest = json.loads(archive.read('bundle.json'))
        helper_code = archive.read('kaggle_grounded.py')
else:
    roots = [path.parent for path in files.rglob('bundle.json')
             if (path.parent/'kaggle_grounded.py').is_file()]
    if archives or len(roots) != 1:
        raise RuntimeError('Attach exactly one stac-grounded-sft-v1.zip or its extracted folder.')
    source = roots[0]
    manifest = json.loads((source/'bundle.json').read_text(encoding='utf-8'))
    helper_code = (source/'kaggle_grounded.py').read_bytes()

if manifest['kind'] != 'stac-grounded-assistant-kaggle-v1':
    raise ValueError('Wrong STAC_BOT bundle')
if hashlib.sha256(helper_code).hexdigest() != manifest['files_sha256']['kaggle_grounded.py']:
    raise ValueError('Kaggle helper checksum differs')
runner = types.ModuleType('local_stac_kaggle')
exec(compile(helper_code, 'kaggle_grounded.py', 'exec'), runner.__dict__)
bundle, environment = runner.setup(source)

# %% Cell 2
RESUME_INPUT = None
runner.run(bundle, environment, resume_input=RESUME_INPUT)

# %% Cell 3
from IPython.display import FileLink, display

display(FileLink(runner.export_result()))
