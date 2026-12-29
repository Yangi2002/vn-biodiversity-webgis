import json
import pytest
import torch
from tokenizers import Tokenizer,models,pre_tokenizers
from stac_bot.dataset import sha
from stac_bot.model import Config,Transformer
from stac_bot.train import evaluate_pretraining


def test_full_validation_evaluation_uses_no_test_or_optimizer(tmp_path):
    corpus=tmp_path/'corpus';corpus.mkdir()
    for part in ('train','validation','test'):
        entries=[{'source_table':'animal','content':'forest tree'}, {'source_table':'plant','content':'tree forest'}]
        (corpus/(part+'.jsonl')).write_text(''.join(json.dumps(x)+'\n' for x in entries),encoding='utf-8')
    manifest={'kind':'stac-language-corpus-v1','files_sha256':{p+'.jsonl':sha(corpus/(p+'.jsonl')) for p in ('train','validation','test')}}
    (corpus/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
    tok=Tokenizer(models.WordLevel({'<pad>':0,'<unk>':1,'<eos>':2,'forest':3,'tree':4},unk_token='<unk>'))
    tok.pre_tokenizer=pre_tokenizers.Whitespace()
    token_path=tmp_path/'tokenizer.json';tok.save(str(token_path))
    cfg=Config(vocab_size=5,context_length=8,hidden_size=8,layers=1,heads=2,dropout=0)
    model=Transformer(cfg)
    from stac_bot import model as model_module
    signature={'dataset':sha(corpus/'manifest.json'),'tokenizer':sha(token_path),'model_code':sha(model_module.__file__),'model':cfg.__dict__}
    checkpoint=tmp_path/'synthetic.pt';torch.save({'signature':signature,'model':model.state_dict(),'step':0},checkpoint)
    result=evaluate_pretraining(corpus,token_path,checkpoint,device='cpu',batch_size=2)
    assert result['documents']==2 and result['test_used'] is False
    assert set(result['by_source'])=={'animal','plant'}
    assert result['loss']>0 and result['perplexity']>0
    signature['dataset']='different';torch.save({'signature':signature,'model':model.state_dict(),'step':0},checkpoint)
    with pytest.raises(ValueError,match='mismatch'):evaluate_pretraining(corpus,token_path,checkpoint,device='cpu')
