# %% Cell 1
import hashlib
import json
from pathlib import Path
import types
import zipfile

inputs = Path("/kaggle/input")
kind = "stac-catalog-kaggle-v1"
archives = sorted(inputs.rglob("stac-catalog-sft-v1.zip"))
if len(archives) > 1:
    raise RuntimeError("Chỉ attach một ZIP stac-catalog-sft-v1.")
if archives:
    source = archives[0]
    with zipfile.ZipFile(source) as archive:
        manifest = json.loads(archive.read("bundle.json"))
        code = archive.read("kaggle_grounded.py")
else:
    roots = [path.parent for path in inputs.rglob("bundle.json")
             if (path.parent/"kaggle_grounded.py").is_file()
             and json.loads(path.read_text(encoding="utf-8")).get("kind") == kind]
    if len(roots) != 1:
        raise RuntimeError("Attach ZIP stac-catalog-sft-v1 hoặc đúng thư mục đã giải nén.")
    source = roots[0]
    manifest = json.loads((source/"bundle.json").read_text(encoding="utf-8"))
    code = (source/"kaggle_grounded.py").read_bytes()

if manifest["kind"] != kind:
    raise ValueError("Sai loại bundle.")
if hashlib.sha256(code).hexdigest() != manifest["files_sha256"]["kaggle_grounded.py"]:
    raise ValueError("Checksum Kaggle helper không khớp.")
runner = types.ModuleType("stac_catalog_kaggle")
exec(compile(code, "kaggle_grounded.py", "exec"), runner.__dict__)
bundle, environment = runner.setup(source)

# %% Cell 2
RESUME_INPUT = None
runner.run(bundle, environment, resume_input=RESUME_INPUT)

# %% Cell 3
from IPython.display import FileLink, display

display(FileLink(runner.export_result()))
