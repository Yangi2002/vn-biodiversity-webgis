# %% Cell 1
import hashlib
import json
from pathlib import Path
import types
import zipfile

inputs = Path("/kaggle/input")
kind = "stac-grounding-80-kaggle-v1"
archives = list(inputs.rglob("stac-grounding-80-v1.zip"))
if len(archives) == 1:
    source = archives[0]
    with zipfile.ZipFile(source) as archive:
        manifest = json.loads(archive.read("bundle.json"))
        code = archive.read("kaggle_grounded.py")
else:
    roots = [p.parent for p in inputs.rglob("bundle.json")
             if (p.parent/"kaggle_grounded.py").is_file()
             and json.loads(p.read_text(encoding="utf-8")).get("kind") == kind]
    if archives or len(roots) != 1:
        raise RuntimeError("Attach đúng một stac-grounding-80-v1.zip hoặc thư mục đã giải nén.")
    source = roots[0]
    manifest = json.loads((source/"bundle.json").read_text(encoding="utf-8"))
    code = (source/"kaggle_grounded.py").read_bytes()
if manifest["kind"] != kind or hashlib.sha256(code).hexdigest() != manifest["files_sha256"]["kaggle_grounded.py"]:
    raise ValueError("Gói huấn luyện hoặc checksum không khớp.")
runner = types.ModuleType("stac_grounding_80")
exec(compile(code,"kaggle_grounded.py","exec"),runner.__dict__)
bundle, environment = runner.setup(source)

# %% Cell 2
RESUME_INPUT = None
runner.run(bundle, environment, resume_input=RESUME_INPUT)

# %% Cell 3
from IPython.display import FileLink, display

display(FileLink(runner.export_result()))
