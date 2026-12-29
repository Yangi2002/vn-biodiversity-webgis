import ast
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath

import pytest


def helpers():
    path=Path(__file__).resolve().parents[1]/'kaggle'/'pretrain_cells.py'
    tree=ast.parse(path.read_text(encoding='utf-8'))
    functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in {'discover','unpack_checked'}]
    scope={'Path':Path,'PurePosixPath':PurePosixPath,'zipfile':zipfile,'stat':stat,'shutil':shutil}
    exec(compile(ast.Module(body=functions,type_ignores=[]),str(path),'exec'),scope)
    return scope


def test_kaggle_discovers_unpacked_layout_and_rejects_ambiguity(tmp_path):
    h=helpers();(tmp_path/'src/stac_bot').mkdir(parents=True)
    (tmp_path/'src/stac_bot/__main__.py').write_text('')
    (tmp_path/'stac-corpus-v1').mkdir()
    (tmp_path/'stac-corpus-v1/manifest.json').write_text('{}')
    (tmp_path/'stac-tokenizer-v1.json').write_text('{}')
    assert h['discover'](tmp_path)[0]==tmp_path/'src'
    (tmp_path/'duplicate').mkdir()
    (tmp_path/'duplicate/stac-tokenizer-v1.json').write_text('{}')
    assert h['discover'](tmp_path) is None


def test_kaggle_zip_paths_are_checked_before_writing(tmp_path):
    h=helpers();archive=tmp_path/'fixture.zip';stage=tmp_path/'stage';stage.mkdir()
    with zipfile.ZipFile(archive,'w') as z:z.writestr('../outside.txt','bad')
    with pytest.raises(ValueError,match='không an toàn'):h['unpack_checked'](archive,stage)
    assert not (tmp_path/'outside.txt').exists()
    with zipfile.ZipFile(archive,'w') as z:z.writestr('src\\stac_bot\\__main__.py','ok')
    h['unpack_checked'](archive,stage)
    assert (stage/'src/stac_bot/__main__.py').read_text()=='ok'
