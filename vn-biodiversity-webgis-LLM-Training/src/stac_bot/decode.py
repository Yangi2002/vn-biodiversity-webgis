"""Batched cached greedy decoding using the native model's unchanged weights."""
import torch
from torch.nn import functional as F


def step(model,ids,positions,valid_keys,cache=None):
    cfg=model.config;b,length=ids.shape;heads=cfg.heads;dim=cfg.hidden_size//heads
    x=model.tokens(ids)+model.positions(positions)
    result=[]
    for index,block in enumerate(model.blocks):
        qkv=F.linear(block.norm1(x),block.attn.in_proj_weight,block.attn.in_proj_bias)
        q,k,v=[t.reshape(b,length,heads,dim).transpose(1,2) for t in qkv.chunk(3,dim=-1)]
        if cache is not None:
            k=torch.cat((cache[index][0],k),dim=2);v=torch.cat((cache[index][1],v),dim=2)
        if cache is None:
            causal=torch.ones(length,length,dtype=torch.bool,device=ids.device).tril()
            mask=causal[None,None,:,:]&valid_keys[:,None,None,:]
        else:mask=valid_keys[:,None,None,:]
        a=F.scaled_dot_product_attention(q,k,v,attn_mask=mask,dropout_p=0.0)
        a=a.transpose(1,2).reshape(b,length,cfg.hidden_size)
        x=x+block.dropout(block.attn.out_proj(a));x=x+block.ff(block.norm2(x))
        result.append((k,v))
    return model.norm(x),result


def greedy_batch(model,prefixes,eos,pad,budget=96,device='cpu'):
    if model.training:raise ValueError('Cached decoder requires eval mode')
    if not prefixes or any(not p or len(p)>model.config.context_length for p in prefixes):raise ValueError('Invalid prompts')
    b=len(prefixes);lengths=torch.tensor([len(p) for p in prefixes],device=device);maximum=int(lengths.max())
    ids=torch.full((b,maximum),pad,dtype=torch.long,device=device)
    for i,p in enumerate(prefixes):ids[i,:len(p)]=torch.tensor(p,device=device)
    positions=torch.arange(maximum,device=device).expand(b,-1)
    valid=torch.arange(maximum,device=device)[None,:]<lengths[:,None]
    output=[[] for _ in prefixes];reasons=['limit']*b;done=[False]*b
    budgets=[min(budget,model.config.context_length-len(p)+1) for p in prefixes]
    with torch.inference_mode():
        hidden,cache=step(model,ids,positions,valid)
        hidden=hidden[torch.arange(b,device=device),lengths-1]
        for offset in range(max(budgets)):
            tokens=model.output(hidden).argmax(-1)
            for i,token in enumerate(tokens.tolist()):
                if done[i]:continue
                if token==eos:done[i]=True;reasons[i]='eos'
                else:output[i].append(token)
                if offset+1>=budgets[i]:done[i]=True
            if all(done):break
            valid=torch.cat((valid,torch.ones((b,1),dtype=torch.bool,device=device)),dim=1)
            pos=(lengths+offset).clamp(max=model.config.context_length-1)[:,None]
            hidden,cache=step(model,tokens[:,None],pos,valid,cache)
            hidden=hidden[:,0]
    return list(zip(output,reasons))
