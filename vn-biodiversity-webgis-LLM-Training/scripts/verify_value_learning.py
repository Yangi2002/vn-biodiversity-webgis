"""Static syntax, snapshot and archive verification. Never loads a model or runs tests."""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biodiversity_ai.llm.value_standard_tuning import verify


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args()
    root = args.bundle.resolve()
    manifest, data = verify(root)
    files = list((root / "src").rglob("*.py")) + [root / "RUN_KAGGLE_CELL.py"]
    for path in files:
        ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    cell = (root / "RUN_KAGGLE_CELL.py").read_text(encoding="utf-8")
    assignments = [n for n in ast.parse(cell).body if isinstance(n, ast.Assign)]
    pinned = next(ast.literal_eval(n.value) for n in assignments
                  if any(isinstance(t, ast.Name) and t.id == "BUNDLE_ID" for t in n.targets))
    if pinned != manifest["bundle_id"]:
        raise ValueError("Cell is pinned to a different bundle")
    checked = 0
    with ZipFile(root.with_suffix(".zip")) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate archive entries")
        expected = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        if set(names) != expected:
            raise ValueError("ZIP/tree file set mismatch")
        for name, digest in manifest["files_sha256"].items():
            with archive.open(name) as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != digest:
                raise ValueError(f"ZIP differs from frozen file: {name}")
            checked += 1
        if json.loads(archive.read("value-standard-manifest.json")) != manifest:
            raise ValueError("ZIP manifest differs")
    print(json.dumps({"bundle_id": pinned, "archive_files_hashed": checked, "python_files_parsed": len(files),
        "records": {p: len(rows) for p, rows in data.items()}, "checkpoint_sha256": manifest["standard_sha256"],
        "model_loaded": False, "tests_executed": False, "training_executed": False}, ensure_ascii=True))
