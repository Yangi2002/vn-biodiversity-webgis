import importlib.util
import json
import zipfile
from pathlib import Path

import pytest
from tokenizers import Tokenizer, models
from stac_bot.dataset import sha


def test_package_uses_posix_paths_and_refuses_overwrite(tmp_path):
    script=Path(__file__).resolve().parents[1]/'kaggle'/'package_pretrain.py'
    spec=importlib.util.spec_from_file_location('stac_package_fixture',script)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source=tmp_path/'src'/'stac_bot';source.mkdir(parents=True)
    (source/'__main__.py').write_text('pass',encoding='utf-8')
    corpus=tmp_path/'datasets'/'stac-corpus-v1';corpus.mkdir(parents=True)
    for name in ('train.jsonl','validation.jsonl','test.jsonl'):
        (corpus/name).write_text('{}\n',encoding='utf-8')
    manifest={'kind':'stac-language-corpus-v1','files_sha256':{name:sha(corpus/name) for name in ('train.jsonl','validation.jsonl','test.jsonl')}}
    (corpus/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
    token=tmp_path/'artifacts'/'tokenizers'/'stac-tokenizer-v1.json';token.parent.mkdir(parents=True)
    Tokenizer(models.WordLevel({'<pad>':0,'<unk>':1,'<eos>':2},unk_token='<unk>')).save(str(token))
    output=tmp_path/'fixture.zip';module.package(tmp_path,output)
    with zipfile.ZipFile(output) as z:
        assert 'src/stac_bot/__main__.py' in z.namelist()
        assert 'stac-corpus-v1/manifest.json' in z.namelist()
        assert not any('\\' in name for name in z.namelist())
        assert z.testzip() is None
    with pytest.raises(FileExistsError):module.package(tmp_path,output)
