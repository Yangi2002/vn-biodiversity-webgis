"""Native Transformer inference on retrieved sources, clearly labeled raw output."""
import re
from pathlib import Path
from .dataset import sha
from .train import render_prompt


class Generator:
    def __init__(self,checkpoint,tokenizer_path,device='cpu'):
        import torch
        from tokenizers import Tokenizer
        from .model import Config,Transformer
        self.torch=torch;self.device=device;self.tokenizer=Tokenizer.from_file(str(tokenizer_path))
        state=torch.load(checkpoint,map_location='cpu',weights_only=True)
        self.tokenizer_sha256=sha(tokenizer_path)
        if state.get('signature',{}).get('tokenizer')!=self.tokenizer_sha256:raise ValueError('Checkpoint/tokenizer mismatch')
        self.config=Config(**state['signature']['model']);self.model=Transformer(self.config).to(device)
        self.model.load_state_dict(state['model']);self.model.eval();self.checkpoint_sha256=sha(checkpoint)

    def answer(self,question,documents,budget=None,*,prompt_style=None):
        if not isinstance(question,str) or not question.strip():raise ValueError('Invalid question')
        if budget is None:budget=192 if re.search(r'thông tin|giới thiệu|mô tả|chi tiết',question,re.I) else 96
        if not isinstance(question,str) or not question.strip() or not 1<=budget<=self.config.context_length:
            raise ValueError('Invalid question or answer budget')
        from .context import pack
        selected,omitted=pack(question,documents,self.tokenizer,self.config.context_length,budget,prompt_style=prompt_style)
        if not selected:return {'status':'no_evidence','answer':'Không đủ bằng chứng để trả lời.','sources':[]}
        prefix=self.tokenizer.encode(render_prompt(question,selected,prompt_style)).ids
        from .decode import greedy_batch
        generated,reason=greedy_batch(self.model,[prefix],self.tokenizer.token_to_id('<eos>'),self.tokenizer.token_to_id('<pad>'),budget,self.device)[0]
        answer=self.tokenizer.decode(generated,skip_special_tokens=True).strip()
        citations={int(x) for x in re.findall(r'\[(\d+)\]',answer)}
        return {'status':'generated','answer':answer,'sources':selected,'checkpoint_sha256':self.checkpoint_sha256,
                'finish_reason':'token_limit' if reason=='limit' else reason,'citation_numbers_valid':bool(citations) and citations<={e['number'] for e in selected},
                'generation_budget':budget,'prompt_tokens':len(prefix),'generated_tokens':len(generated),
                'omitted_document_ids':omitted,
                'groundedness_verified':False}
