import torch
from stac_bot.model import Config,Transformer
from stac_bot.decode import greedy_batch


def test_cached_batch_matches_original_greedy_for_ragged_prompts():
    torch.manual_seed(11)
    model=Transformer(Config(vocab_size=15,context_length=16,hidden_size=12,layers=2,heads=3,dropout=0)).eval()
    prefixes=[[3,4,5],[6,7,8,9,10]];expected=[]
    for prefix in prefixes:
        generated=[];reason='limit'
        with torch.inference_mode():
            for _ in range(6):
                logits,_=model(torch.tensor([prefix+generated]));t=int(logits[0,-1].argmax())
                if t==2:reason='eos';break
                generated.append(t)
        expected.append((generated,reason))
    assert greedy_batch(model,prefixes,eos=2,pad=0,budget=6)==expected


def test_cached_decoder_obeys_context_capacity():
    model=Transformer(Config(vocab_size=10,context_length=8,hidden_size=8,layers=1,heads=2,dropout=0)).eval()
    results=greedy_batch(model,[[3]*8,[4]*3],eos=2,pad=0,budget=6)
    assert len(results[0][0])<=1 and len(results[1][0])<=6
