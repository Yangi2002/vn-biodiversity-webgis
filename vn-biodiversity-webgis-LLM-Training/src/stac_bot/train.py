"""Explicit tokenizer and native Transformer pretraining; no work on import."""
from pathlib import Path
import hashlib,json,os,random

from .dataset import sha


def verify_dataset(root):
    root=Path(root);manifest=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('kind')!='stac-language-corpus-v1':raise ValueError('Wrong corpus')
    if set(manifest.get('files_sha256',{}))!={'train.jsonl','validation.jsonl','test.jsonl'}:
        raise ValueError('Corpus manifest must bind all three partitions')
    for name,expected in manifest['files_sha256'].items():
        if Path(name).name!=name or sha(root/name)!=expected:raise ValueError('Dataset checksum mismatch')
    return manifest


def rows(path):
    with Path(path).open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():yield json.loads(line)


def select_validation(records, limit=256):
    """Deterministic, source-balanced pilot selection; never reads the test split."""
    from collections import Counter, defaultdict
    if limit<1:raise ValueError('Validation limit must be positive')
    grouped=defaultdict(list)
    for row in records:
        group=str(row.get('source_table') or 'unknown')
        identity=json.dumps([group,row.get('entity_id'),row.get('field'),row.get('content_sha256'),row.get('content')],ensure_ascii=False,separators=(',',':'))
        grouped[group].append((hashlib.sha256(identity.encode('utf-8')).hexdigest(),identity,row))
    for group in grouped:grouped[group].sort(key=lambda item:(item[0],item[1]))
    selected=[];offsets=Counter()
    while len(selected)<limit:
        added=False
        for group in sorted(grouped):
            offset=offsets[group]
            if offset<len(grouped[group]):
                selected.append((group,grouped[group][offset][2]));offsets[group]+=1;added=True
                if len(selected)==limit:break
        if not added:break
    summary={'method':'deterministic_source_balanced_v1','selected':len(selected),
             'available_by_source':{k:len(v) for k,v in sorted(grouped.items())},
             'selected_by_source':dict(sorted(offsets.items()))}
    return selected,summary


def tokenizer_build(dataset,output,vocab_size=16000):
    from tokenizers import Tokenizer,models,pre_tokenizers,decoders,trainers
    verify_dataset(dataset);output=Path(output)
    if output.exists():raise FileExistsError('Tokenizer output already exists')
    if not 256<=vocab_size<=100000:raise ValueError('Invalid vocabulary size')
    tok=Tokenizer(models.BPE(unk_token='<unk>'));tok.pre_tokenizer=pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder=decoders.ByteLevel()
    tok.train_from_iterator((r['content'] for r in rows(Path(dataset)/'train.jsonl')),
        trainer=trainers.BpeTrainer(vocab_size=vocab_size,special_tokens=['<pad>','<unk>','<eos>'],initial_alphabet=pre_tokenizers.ByteLevel.alphabet()))
    output.parent.mkdir(parents=True,exist_ok=True);tok.save(str(output))
    return {'tokenizer':str(output),'sha256':sha(output),'vocab_size':tok.get_vocab_size()}


def validate_sft(row):
    """Only explicitly reviewed, source-cited QA can enter SFT."""
    import re
    if row.get('approved') is not True or not all(isinstance(row.get(k),str) and row[k].strip() for k in ('question','answer','entity_id')):
        raise ValueError('SFT requires approved question and answer')
    human=row.get('human_reviewed') is True and isinstance(row.get('reviewer'),str) and bool(row['reviewer'].strip())
    audit=row.get('source_review') or {}
    verified=(row.get('human_reviewed') is False and row.get('review_method')=='source_verification'
              and row.get('source_verified') is True and isinstance(audit,dict)
              and isinstance(audit.get('audit_sha256'),str) and len(audit['audit_sha256'])==64
              and audit.get('example_id')==row.get('example_id'))
    if not human and not verified:raise ValueError('SFT requires named human review or traceable source verification')
    evidence=row.get('evidence')
    if not isinstance(evidence,list):raise ValueError('SFT evidence must be a list')
    if row.get('should_abstain') is True:
        if evidence or row['answer'].strip()!='Không đủ bằng chứng để trả lời.':
            raise ValueError('Reviewed refusal requires empty evidence and explicit refusal')
        return True
    if not evidence:raise ValueError('SFT requires source evidence')
    numbers=set()
    for e in evidence:
        if not isinstance(e,dict) or not isinstance(e.get('number'),int) or e['number']<1 or e['number'] in numbers or not e.get('content') or not e.get('source_url'):
            raise ValueError('Each SFT source needs a unique number, content and source URL')
        numbers.add(e['number'])
    cited={int(v) for v in re.findall(r'\[(\d+)\]',row['answer'])}
    if not cited or not cited<=numbers:raise ValueError('Missing or invalid SFT citation')
    return True


def sft_prompt(row):
    validate_sft(row)
    return render_prompt(row['question'],row['evidence'],row.get('prompt_style'))


def render_prompt(question,evidence,style=None):
    if style=='grounded_assistant_v1':
        from .grounded_answer import render_grounded_prompt
        return render_grounded_prompt(question,evidence)
    if style=='species_description_v2':
        from .species_prompt import render_species_prompt
        return render_species_prompt(question,evidence)
    evidence_text='\n'.join(f"[{e['number']}] {e['content']}" for e in evidence)
    return f"Chỉ sử dụng nguồn được cung cấp; nếu thiếu bằng chứng hãy nói rõ.\nCâu hỏi: {question}\nNguồn:\n{evidence_text}\nTrả lời:"


def encode_sft(row,tokenizer,context):
    prefix=tokenizer.encode(sft_prompt(row)).ids
    answer=tokenizer.encode(' '+row['answer'].strip()).ids+[tokenizer.token_to_id('<eos>')]
    if not prefix or len(prefix)+len(answer)-1>context:raise ValueError('SFT example exceeds context')
    return {'input_ids':(prefix+answer)[:-1], 'labels':([-100]*len(prefix)+answer)[1:]}


def reviewed_sft_splits(train_path,validation_path):
    train=list(rows(train_path));validation=list(rows(validation_path))
    if not train or not validation:raise ValueError('SFT train and validation must be nonempty')
    for item in train+validation:validate_sft(item)
    if {r['entity_id'] for r in train} & {r['entity_id'] for r in validation}:
        raise ValueError('SFT entity leakage across train and validation')
    def content_keys(items):
        return {hashlib.sha256(' '.join(e['content'].casefold().split()).encode()).hexdigest() for r in items for e in r['evidence']}
    if content_keys(train)&content_keys(validation):raise ValueError('SFT evidence leakage across train and validation')
    return train,validation


def shuffled_epoch_indices(size,epoch):
    if size<1 or epoch<0:raise ValueError('Invalid epoch')
    order=list(range(size));random.Random(3407+epoch).shuffle(order)
    return order


def fine_tune(train_path,validation_path,tokenizer_path,parent,output,*,steps,batch_size=4,device='cuda',resume=False,eval_every=250,policy=None,baseline_evaluation=None):
    """Explicit paragraph SFT; generation validation selects checkpoints and controls patience."""
    from .sft_training import train
    return train(train_path,validation_path,tokenizer_path,parent,output,steps=steps,batch_size=batch_size,
                 device=device,resume=resume,eval_every=eval_every,policy=policy,baseline_evaluation=baseline_evaluation)


def make_batch(sequences,context,pad,torch,device,rng):
    samples=[]
    for sequence in sequences:
        start=rng.randrange(max(1,len(sequence)-context))
        segment=sequence[start:start+context+1]
        if len(segment)<2:raise ValueError('Training document too short')
        samples.append((segment[:-1],segment[1:]))
    length=max(len(x) for x,_ in samples)
    x=torch.full((len(samples),length),pad,dtype=torch.long,device=device)
    y=torch.full((len(samples),length),-100,dtype=torch.long,device=device)
    for i,(inputs,targets) in enumerate(samples):
        x[i,:len(inputs)]=torch.tensor(inputs,device=device);y[i,:len(targets)]=torch.tensor(targets,device=device)
    return x,y


def evaluate_pretraining(dataset,tokenizer_path,checkpoint,*,device='cuda',batch_size=4):
    """Evaluate one fixed window per validation document, without touching test."""
    import math
    import torch
    from collections import defaultdict
    from tokenizers import Tokenizer
    from .model import Config,Transformer
    if device=='cuda' and not torch.cuda.is_available():raise RuntimeError('CUDA unavailable; choose a GPU')
    if not 1<=batch_size<=32:raise ValueError('Invalid batch size')
    root=Path(dataset);verify_dataset(root)
    state=torch.load(checkpoint,map_location='cpu',weights_only=True);sig=state.get('signature',{})
    if sig.get('stage') or sig.get('dataset')!=sha(root/'manifest.json') or sig.get('tokenizer')!=sha(tokenizer_path):
        raise ValueError('Checkpoint, corpus or tokenizer mismatch')
    if sig.get('model_code')!=sha(Path(__file__).with_name('model.py')):
        raise ValueError('Checkpoint model code differs from current model code')
    tok=Tokenizer.from_file(str(tokenizer_path));pad=tok.token_to_id('<pad>');eos=tok.token_to_id('<eos>')
    if pad is None or eos is None:raise ValueError('Tokenizer missing required tokens')
    cfg=Config(**sig['model']);model=Transformer(cfg).to(device);model.load_state_dict(state['model']);model.eval()
    grouped=defaultdict(list)
    for row in rows(root/'validation.jsonl'):
        grouped[str(row.get('source_table') or 'unknown')].append(tok.encode(row['content']).ids+[eos])
    if not grouped:raise ValueError('Validation data is empty')
    details={};total_loss=0.0;total_tokens=0
    with torch.inference_mode():
        for group in sorted(grouped):
            sequences=grouped[group];fixed=random.Random(0);loss_sum=0.0;count_sum=0
            for start in range(0,len(sequences),batch_size):
                x,y=make_batch(sequences[start:start+batch_size],cfg.context_length,pad,torch,device,fixed)
                _,loss=model(x,y);count=int(y.ne(-100).sum())
                if not torch.isfinite(loss):raise ValueError('Non-finite validation loss')
                loss_sum+=float(loss)*count;count_sum+=count
            mean=loss_sum/count_sum;total_loss+=loss_sum;total_tokens+=count_sum
            details[group]={'documents':len(sequences),'target_tokens':count_sum,'loss':mean,
                            'perplexity':math.exp(mean) if mean<700 else None}
    overall=total_loss/total_tokens
    return {'stage':'pretraining_validation','checkpoint_sha256':sha(checkpoint),'dataset_manifest_sha256':sha(root/'manifest.json'),
            'tokenizer_sha256':sha(tokenizer_path),'step':state['step'],'documents':sum(len(x) for x in grouped.values()),
            'target_tokens':total_tokens,'loss':overall,'perplexity':math.exp(overall) if overall<700 else None,
            'by_source':details,'test_used':False,
            'limitations':['One deterministic window per validation document; long documents are not fully evaluated.',
                           'Loss and perplexity do not measure factual accuracy or grounded answering.']}


def validate_pretraining_parent(state, signature):
    """Check lineage before continuing with optimizer and RNG state intact."""
    parent=state.get('signature',{})
    if parent.get('stage'):raise ValueError('Parent is not a pretraining checkpoint')
    for key in ('dataset','tokenizer','model','model_code','batch_size','eval_every','device','torch_version'):
        if parent.get(key)!=signature.get(key):raise ValueError('Incompatible continuation: '+key)
    if not isinstance(state.get('step'),int) or state['step']>=signature['steps']:
        raise ValueError('Continuation requires total steps greater than parent step')
    if not all(k in state for k in ('model','optimizer','rng','torch_rng','cuda_rng','best')):
        raise ValueError('Parent lacks optimizer or RNG state')


def pretrain(dataset,tokenizer_path,output,*,steps,batch_size=4,device='cuda',resume=False,eval_every=100,continue_from=None):
    """User-invoked bounded pretraining; exact data/config-bound resume."""
    import torch
    from tokenizers import Tokenizer
    from .model import Config,Transformer
    if steps<1 or not 1<=batch_size<=32 or eval_every<1:raise ValueError('Invalid training budget')
    if device=='cuda' and not torch.cuda.is_available():raise RuntimeError('CUDA unavailable; choose a GPU')
    root=Path(dataset);verify_dataset(root);out=Path(output)
    tok=Tokenizer.from_file(str(tokenizer_path));eos=tok.token_to_id('<eos>');pad=tok.token_to_id('<pad>')
    if eos is None or pad is None:raise ValueError('Tokenizer missing required tokens')
    cfg=Config(vocab_size=tok.get_vocab_size());signature={'dataset':sha(root/'manifest.json'),'tokenizer':sha(tokenizer_path),
        'model':cfg.__dict__,'steps':steps,'batch_size':batch_size,'eval_every':eval_every,'device':device,
        'model_code':sha(Path(__file__).with_name('model.py')),'training_code':sha(__file__),'torch_version':str(torch.__version__)}
    parent_data=None
    if continue_from:
        parent_data=torch.load(continue_from,map_location='cpu',weights_only=True)
        validate_pretraining_parent(parent_data,signature)
        signature['continued_from']=sha(continue_from)
    if out.exists() and not resume:raise FileExistsError('Output exists; use resume or new output')
    out.mkdir(parents=True,exist_ok=True);latest=out/'latest.pt'
    if resume and not latest.exists():raise FileNotFoundError('No checkpoint to resume')
    training=[tok.encode(r['content']).ids+[eos] for r in rows(root/'train.jsonl')]
    validation_rows,validation_summary=select_validation(rows(root/'validation.jsonl'))
    validation=[(group,tok.encode(row['content']).ids+[eos]) for group,row in validation_rows]
    if not training or not validation:raise ValueError('Missing training or validation data')
    print(json.dumps({'validation_selection':validation_summary,'limitation':'Source-balanced sample; not full validation or a measure of factual groundedness.'},ensure_ascii=False),flush=True)
    torch.manual_seed(3407);rng=random.Random(3407);model=Transformer(cfg).to(device)
    optimizer=torch.optim.AdamW(model.parameters(),lr=3e-4,weight_decay=0.01);step=0;best=float('inf')
    if resume or parent_data is not None:
        state=torch.load(latest,map_location='cpu',weights_only=True) if resume else parent_data
        if resume and state['signature']!=signature:raise ValueError('Resume data or configuration differs')
        model.load_state_dict(state['model']);optimizer.load_state_dict(state['optimizer']);step=state['step'];best=state['best']
        rng.setstate(state['rng']);torch.set_rng_state(state['torch_rng'])
        if device=='cuda':torch.cuda.set_rng_state_all(state['cuda_rng'])
        if not resume:
            # A new run's best is selected independently; the parent remains untouched.
            best=float('inf')
    while step<steps:
        model.train();batch=[training[rng.randrange(len(training))] for _ in range(batch_size)]
        x,y=make_batch(batch,cfg.context_length,pad,torch,device,rng);optimizer.zero_grad(set_to_none=True)
        _,loss=model(x,y)
        if not torch.isfinite(loss):raise ValueError('Non-finite loss')
        loss.backward();torch.nn.utils.clip_grad_norm_(model.parameters(),1.0,error_if_nonfinite=True);optimizer.step();step+=1
        if step%eval_every==0 or step==steps:
            model.eval();total=0.0;tokens=0;fixed=random.Random(0)
            with torch.inference_mode():
                for start in range(0,len(validation),batch_size):
                    batch_validation=validation[start:start+batch_size]
                    x,y=make_batch([item[1] for item in batch_validation],cfg.context_length,pad,torch,device,fixed)
                    _,val=model(x,y);count=int(y.ne(-100).sum());total+=float(val)*count;tokens+=count
            current=total/tokens
            if not torch.isfinite(torch.tensor(current)):raise ValueError('Non-finite validation loss')
            is_best=current<best;best=min(best,current)
            payload={'signature':signature,'model':model.state_dict(),'optimizer':optimizer.state_dict(),'step':step,'best':best,
                     'rng':rng.getstate(),'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all() if device=='cuda' else [],
                     'validation_selection':validation_summary}
            tmp=out/'latest.pt.tmp';torch.save(payload,tmp);os.replace(tmp,latest)
            if is_best:
                tmp=out/'best.pt.tmp';torch.save(payload,tmp);os.replace(tmp,out/'best.pt')
            print(json.dumps({'step':step,'train_loss':float(loss.detach()),'validation_loss':current,'best_validation_loss':best}),flush=True)
    return {'status':'completed','steps':step,'checkpoint':str(latest),'best_validation_loss':best}
