import torch
from stac_bot.model import Config,Transformer


def test_causality_and_finite_gradients():
    torch.manual_seed(3)
    m=Transformer(Config(vocab_size=32,context_length=16,hidden_size=16,layers=2,heads=2,dropout=0)).eval()
    x=torch.tensor([[1,2,3,4,5]])
    other=x.clone();other[0,3:]=torch.tensor([8,9])
    first,_=m(x);second,_=m(other)
    assert torch.allclose(first[:,:3],second[:,:3],atol=1e-6)
    _,loss=m(x,torch.tensor([[-100,-100,4,5,6]]));loss.backward()
    assert torch.isfinite(loss) and torch.isfinite(m.tokens.weight.grad).all()
    assert m.tokens.weight.data_ptr()==m.output.weight.data_ptr()
