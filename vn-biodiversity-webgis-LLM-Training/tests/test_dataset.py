import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from stac_bot import corpus, dataset


def test_cross_split_duplicate_text_cannot_leak(tmp_path,monkeypatch):
    rows=[{'partition':'train','content_sha256':'same','content':'same'},
          {'partition':'test','content_sha256':'same','content':'same'}]
    rows += [{'partition':p,'content_sha256':p,'content':p} for p in ('train','validation','test')]
    monkeypatch.setattr(corpus,'stream_corpus',lambda:iter(rows))
    out=tmp_path/'dataset';meta=dataset.build(out)
    assert meta['counts']['cross_split_duplicates_excluded']==2
    assert all(len((out/(p+'.jsonl')).read_text(encoding='utf-8').splitlines())==1 for p in ('train','validation','test'))
    with pytest.raises(FileExistsError):dataset.build(out)


def test_kaggle_training_imports_without_postgres_driver():
    source = Path(dataset.__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, '-c',
         "import sys; sys.modules['psycopg'] = None; "
         "import stac_bot.sft_run, stac_bot.sft_training, stac_bot.evaluate, stac_bot.context"],
        env={**os.environ, 'PYTHONPATH': str(source)},
        check=True,
    )
