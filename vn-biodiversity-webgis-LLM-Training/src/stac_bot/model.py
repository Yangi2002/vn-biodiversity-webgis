"""Native decoder-only Transformer, initialized from random weights."""
from dataclasses import dataclass
import torch
from torch import nn
from torch.nn import functional as F


@dataclass(frozen=True)
class Config:
    vocab_size: int
    context_length: int = 512
    hidden_size: int = 384
    layers: int = 6
    heads: int = 6
    dropout: float = 0.1

    def __post_init__(self):
        if min(self.vocab_size,self.context_length,self.hidden_size,self.layers,self.heads) < 1 or self.hidden_size % self.heads or not 0 <= self.dropout < 1:
            raise ValueError('Invalid Transformer dimensions')


class Block(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.norm1=nn.LayerNorm(cfg.hidden_size)
        self.attn=nn.MultiheadAttention(cfg.hidden_size,cfg.heads,dropout=cfg.dropout,batch_first=True)
        self.norm2=nn.LayerNorm(cfg.hidden_size)
        self.ff=nn.Sequential(nn.Linear(cfg.hidden_size,4*cfg.hidden_size),nn.GELU(),
                              nn.Linear(4*cfg.hidden_size,cfg.hidden_size),nn.Dropout(cfg.dropout))
        self.dropout=nn.Dropout(cfg.dropout)

    def forward(self,x,mask):
        q=self.norm1(x)
        a,_=self.attn(q,q,q,attn_mask=mask,need_weights=False)
        x=x+self.dropout(a)
        return x+self.ff(self.norm2(x))


class Transformer(nn.Module):
    def __init__(self,cfg):
        super().__init__()
        self.config=cfg
        self.tokens=nn.Embedding(cfg.vocab_size,cfg.hidden_size)
        self.positions=nn.Embedding(cfg.context_length,cfg.hidden_size)
        self.blocks=nn.ModuleList(Block(cfg) for _ in range(cfg.layers))
        self.norm=nn.LayerNorm(cfg.hidden_size)
        self.output=nn.Linear(cfg.hidden_size,cfg.vocab_size,bias=False)
        self.output.weight=self.tokens.weight
        self.register_buffer('mask',torch.ones(cfg.context_length,cfg.context_length,dtype=torch.bool).triu(1),persistent=False)
        self.apply(self._initialize)

    @staticmethod
    def _initialize(module):
        if isinstance(module,(nn.Linear,nn.Embedding)):
            nn.init.normal_(module.weight,mean=0.0,std=0.02)
            if isinstance(module,nn.Linear) and module.bias is not None:nn.init.zeros_(module.bias)

    def forward(self,ids,labels=None):
        if ids.ndim!=2 or ids.dtype!=torch.long or not 0<ids.shape[1]<=self.config.context_length:
            raise ValueError('Expected integer batch with valid context length')
        x=self.tokens(ids)+self.positions(torch.arange(ids.shape[1],device=ids.device))
        for block in self.blocks:x=block(x,self.mask[:ids.shape[1],:ids.shape[1]])
        logits=self.output(self.norm(x))
        if labels is None:return logits,None
        if labels.shape!=ids.shape or labels.dtype!=torch.long or not labels.ne(-100).any():
            raise ValueError('Labels must match inputs and contain supervised targets')
        return logits,F.cross_entropy(logits.reshape(-1,logits.shape[-1]),labels.reshape(-1),ignore_index=-100)
