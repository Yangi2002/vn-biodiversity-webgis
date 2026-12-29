import json
import pytest
from stac_bot.sft_run import check
from stac_bot.dataset import sha
from stac_bot.train import shuffled_epoch_indices


def test_sft_bundle_rejects_changed_data_or_wrong_parent(tmp_path):
    data=tmp_path/'train.jsonl';data.write_text('fixture')
    parent=tmp_path/'parent.pt';parent.write_bytes(b'synthetic fixture; not a model')
    manifest={'kind':'stac-sft-kaggle-v1','files_sha256':{'train.jsonl':sha(data)},'parent_sha256':sha(parent)}
    (tmp_path/'bundle.json').write_text(json.dumps(manifest))
    check(tmp_path,parent)
    data.write_text('changed')
    with pytest.raises(ValueError,match='changed'):check(tmp_path,parent)
    data.write_text('fixture');parent.write_bytes(b'wrong')
    with pytest.raises(ValueError,match='parent'):check(tmp_path,parent)


def test_epoch_covers_all_examples_once_including_last_partial_batch():
    order=shuffled_epoch_indices(18521,0)
    batches=[order[i:i+4] for i in range(0,len(order),4)]
    assert len(batches)==4631 and len(batches[-1])==1
    assert sorted(x for batch in batches for x in batch)==list(range(18521))
    assert order==shuffled_epoch_indices(18521,0)
    assert order!=shuffled_epoch_indices(18521,1)
