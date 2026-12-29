"""Paragraph-aware SFT with generation-based selection; runs only when explicitly called."""
import json,math,os,random,shutil
from pathlib import Path
from .dataset import sha
from .quality import SFTPolicy,EarlyStop,generation_metrics


def generation_validation(rows, limit):
    from .train import select_validation
    if rows and all(r.get('quality_axis') for r in rows):
        from .grounding_gate import select_cases
        selected=select_cases(rows,limit)
        return [(r['quality_axis'],r) for r in selected], {'method':'matched_evidence_and_source_axes_v1','selected':len(selected)}
    if rows and all(r.get('catalog_group') for r in rows):
        grouped = [{**r,'source_table':r['catalog_group']+':'+r['kind']} for r in rows]
        environment = [r for r in grouped if r['kind']=='catalog_environment']
        if not environment or limit<4:
            return select_validation(grouped,limit)
        geographic, geo_info = select_validation(environment,min(24,limit//4))
        seen = {row['example_id'] for _,row in geographic}
        other, other_info = select_validation(
            (r for r in grouped if r['example_id'] not in seen),limit-len(geographic))
        return geographic+other, {'environment':geo_info,'other':other_info}
    paragraphs = [row for row in rows if row.get('prompt_style') == 'species_description_v2']
    if not paragraphs:
        return select_validation(({**r,'source_table':r.get('kind','unknown')} for r in rows),limit)
    others = [row for row in rows if row.get('kind') != 'paragraph_description']
    count = min(len(paragraphs), max(1, 3 * limit // 8))
    selected, paragraph_info = select_validation(
        ({**r, 'source_table': r['kind']} for r in paragraphs), count)
    remaining = limit - len(selected)
    if remaining and others:
        replay, other_info = select_validation(
            ({**r, 'source_table': r['kind']} for r in others), remaining)
    else:
        replay, other_info = [], {}
    return selected + replay, {'paragraph': paragraph_info, 'other': other_info}


def copy_atomic(source,target):
    target=Path(target);temporary=target.with_suffix(target.suffix+'.tmp')
    shutil.copy2(source,temporary);os.replace(temporary,target)


def contrast_position(encoding, row, tokenizer):
    alternative=row.get('contrast_answer')
    if alternative is None:
        return None
    expected=[(i,token) for i,token in enumerate(encoding['labels']) if token!=-100]
    other=tokenizer.encode(' '+alternative.strip()).ids+[tokenizer.token_to_id('<eos>')]
    for (i,right),wrong in zip(expected,other):
        if right!=wrong:
            return i,right,wrong
    raise ValueError('Evidence swap must change a supervised token')


def contrast_loss(logits, batch_positions):
    from torch.nn import functional as F

    differences=[logits[i,pos,right]-logits[i,pos,wrong]
                 for i,contrast in enumerate(batch_positions) if contrast is not None
                 for pos,right,wrong in (contrast,)]
    if not differences:
        return logits.new_zeros(())
    import torch
    return F.softplus(1-torch.stack(differences)).mean()


def training_order(rows, epoch, *, paired=False):
    rng=random.Random(3407+epoch)
    if not paired:
        order=list(range(len(rows)))
        rng.shuffle(order)
        return order

    pairs={}
    singles=[]
    for index,row in enumerate(rows):
        if row.get('contrast_fact'):
            pairs.setdefault(row['pair_id'],[]).append(index)
        else:
            singles.append(index)
    if any(len(pair)!=2 for pair in pairs.values()):
        raise ValueError('Both source variants must be present in the training split')
    rng.shuffle(singles)
    even=len(singles)-len(singles)%2
    blocks=[*pairs.values(),*[singles[i:i+2] for i in range(0,even,2)]]
    for block in blocks:
        rng.shuffle(block)
    rng.shuffle(blocks)
    return [index for block in blocks for index in block]+singles[even:]


def generate_metrics(model,tokenizer,examples,device,budget,return_answers=False):
    from .train import render_prompt
    from .decode import greedy_batch
    prefixes=[tokenizer.encode(render_prompt(r['question'],r['evidence'],r.get('prompt_style'))).ids for r in examples]
    if any(len(p)+budget>model.config.context_length for p in prefixes):raise ValueError('Frozen generation set exceeds prompt/answer budget')
    model.eval();answers=[];reasons=[]
    for start in range(0,len(prefixes),4):
        outputs=greedy_batch(model,prefixes[start:start+4],tokenizer.token_to_id('<eos>'),tokenizer.token_to_id('<pad>'),budget,device)
        answers.extend(tokenizer.decode(tokens,skip_special_tokens=True).strip() for tokens,_ in outputs)
        reasons.extend('token_limit' if reason=='limit' else reason for _,reason in outputs)
    metrics=generation_metrics(answers,examples,reasons)
    return (metrics,answers) if return_answers else metrics


def train(train_path,validation_path,tokenizer_path,parent,output,*,steps,batch_size=4,device='cuda',resume=False,eval_every=250,policy=None,baseline_evaluation=None):
    from .train import reviewed_sft_splits,encode_sft,render_prompt
    from .evidence_facts import prepare_contrast,sequence_contrast_loss
    from .model import Config,Transformer
    from tokenizers import Tokenizer
    import torch
    policy=policy or SFTPolicy(eval_every=eval_every)
    train_rows,val_rows=reviewed_sft_splits(train_path,validation_path)
    share=sum(r.get('kind')=='paragraph_description' for r in train_rows)/len(train_rows)
    if share<policy.min_paragraph_share:raise ValueError('Paragraph targets missing/underrepresented; prepare and verify paragraph dataset before GPU training')
    if steps<1 or not 1<=batch_size<=32:raise ValueError('Invalid training budget')
    tok=Tokenizer.from_file(str(tokenizer_path));pad=tok.token_to_id('<pad>')
    if pad is None or tok.token_to_id('<eos>') is None:raise ValueError('Tokenizer specials missing')
    state=torch.load(parent,map_location='cpu',weights_only=True);sig=state.get('signature',{})
    if sig.get('tokenizer')!=sha(tokenizer_path) or sig.get('model_code')!=sha(Path(__file__).with_name('model.py')):raise ValueError('Parent tokenizer/model mismatch')
    if sig.get('stage') not in (None,'sft') or not (sig.get('dataset') or sig.get('parent')):raise ValueError('Expected native pretraining or native SFT lineage')
    cfg=Config(**sig['model'])
    if cfg.vocab_size!=tok.get_vocab_size():raise ValueError('Vocabulary mismatch')
    encoded=[encode_sft(r,tok,cfg.context_length) for r in train_rows]
    field_objective=any(r.get('contrast_fact') for r in train_rows)
    if field_objective and any(r.get('contrast_answer') and not r.get('contrast_fact') for r in train_rows):
        raise ValueError('Fact-span SFT may not mix in the old first-token evidence swaps')
    if field_objective:
        contrasts=[prepare_contrast(item,row,tok) if row.get('contrast_fact') else None
                   for item,row in zip(encoded,train_rows,strict=True)]
    else:
        contrasts=[contrast_position(item,row,tok) for item,row in zip(encoded,train_rows,strict=True)]
    chosen,selection=generation_validation(val_rows,policy.generation_validation_limit)
    validation=[r for _,r in chosen]
    if policy.min_paragraph_share and not any(r.get('kind')=='paragraph_description' for r in validation):
        raise ValueError('Generation validation must contain paragraph tasks')
    if any(len(tok.encode(render_prompt(r['question'],r['evidence'],r.get('prompt_style'))).ids)+policy.generation_budget>cfg.context_length for r in validation):
        raise ValueError('Validation cannot fit generation budget: fix evidence upstream, never silently truncate')
    if device=='cuda' and not torch.cuda.is_available():raise RuntimeError('CUDA unavailable')
    effective=batch_size*policy.gradient_accumulation;steps_per_epoch=math.ceil(len(encoded)/effective)
    paired_order=field_objective and effective%2==0
    total_steps=min(steps,math.ceil(steps_per_epoch*policy.max_epochs))
    # A short run still needs enough evaluations for patience to have an effect.
    from dataclasses import replace
    policy=replace(policy,eval_every=min(policy.eval_every,max(1,math.ceil(total_steps/(policy.patience+1)))))
    signature={'stage':'sft','parent':sha(parent),'tokenizer':sha(tokenizer_path),'train':sha(train_path),'validation':sha(validation_path),
        'steps':total_steps,'batch_size':batch_size,'device':device,'model':cfg.__dict__,'model_code':sha(Path(__file__).with_name('model.py')),
        'training_code':sha(__file__),'quality_code':sha(Path(__file__).with_name('quality.py')),'torch_version':str(torch.__version__),
        'policy':policy.to_dict(),'validation_selection':selection,
        'sampling':'adjacent_evidence_pairs_v1' if paired_order else 'shuffled_epochs_with_accumulation_v2',
        'contrast_margin_weight':0.25 if any(contrasts) else 0,
        'contrast_objective':'same_source_fact_span_and_boundary_v1' if field_objective else 'first_divergent_token_v1',
        'source_code':{name:sha(Path(__file__).with_name(name)) for name in
                       ('train.py','decode.py','evaluate.py','species_prompt.py','grounded_answer.py','evidence_facts.py')}}
    out=Path(output)
    if out.exists() and not resume:raise FileExistsError('Choose a new output or use resume')
    out.mkdir(parents=True,exist_ok=True);latest=out/'latest.pt'
    torch.manual_seed(3407);model=Transformer(cfg).to(device);model.load_state_dict(state['model'])
    optimizer=torch.optim.AdamW(model.parameters(),lr=policy.learning_rate,weight_decay=policy.weight_decay)
    warmup=max(1,int(total_steps*policy.warmup_ratio))
    def scale(s):
        if s<warmup:return (s+1)/warmup
        return 0.1+0.9*0.5*(1+math.cos(math.pi*min(1,(s-warmup)/max(1,total_steps-warmup))))
    scheduler=torch.optim.lr_scheduler.LambdaLR(optimizer,scale);step=0;best_loss=float('inf')
    if resume:
        if not latest.exists():raise FileNotFoundError('No exact optimizer state to resume')
        state=torch.load(latest,map_location='cpu',weights_only=True)
        if state['signature']!=signature:raise ValueError('Resume source/data/policy differs')
        model.load_state_dict(state['model']);optimizer.load_state_dict(state['optimizer']);scheduler.load_state_dict(state['scheduler'])
        torch.set_rng_state(state['torch_rng'])
        if device=='cuda':torch.cuda.set_rng_state_all(state['cuda_rng'])
        step=state['step'];baseline=state['baseline_metrics'];monitor=EarlyStop(baseline,policy.patience,policy.min_delta,state['early_stop']);best_loss=state['best']
        if monitor.state['best_step']:
            best_state=torch.load(out/'best.pt',map_location='cpu',weights_only=True) if (out/'best.pt').exists() else {}
            if best_state.get('signature')!=signature or best_state.get('step')!=monitor.state['best_step']:
                if monitor.state['best_step']!=step:raise ValueError('Best checkpoint missing or inconsistent with resume state')
                copy_atomic(latest,out/'best.pt')
            del best_state
    else:
        if baseline_evaluation is not None:
            from .quality import cases_signature
            if (baseline_evaluation['checkpoint_sha256']!=sha(parent) or baseline_evaluation['tokenizer_sha256']!=sha(tokenizer_path) or
                baseline_evaluation['cases_sha256']!=cases_signature(validation) or baseline_evaluation['generation_budget']!=policy.generation_budget):
                raise ValueError('Frozen baseline generation does not match training validation')
            baseline=baseline_evaluation['generation_metrics']
        else:baseline=generate_metrics(model,tok,validation,device,policy.generation_budget)
        monitor=EarlyStop(baseline,policy.patience,policy.min_delta)
        # Keep the previous model available even if zero new checkpoints pass the gate.
        copy_atomic(parent,out/'parent.pt');copy_atomic(parent,out/'best.pt')
    def batch(examples):
        length=max(len(r['input_ids']) for r in examples)
        x=torch.full((len(examples),length),pad,dtype=torch.long,device=device);y=torch.full_like(x,-100)
        for i,r in enumerate(examples):
            n=len(r['input_ids']);x[i,:n]=torch.tensor(r['input_ids'],device=device);y[i,:n]=torch.tensor(r['labels'],device=device)
        return x,y
    stop=monitor.state['bad_evaluations']>=policy.patience
    previous_epoch=-1
    while step<total_steps and not stop:
        epoch,offset=divmod(step,steps_per_epoch)
        if epoch!=previous_epoch:
            order=training_order(train_rows,epoch,paired=paired_order)
            previous_epoch=epoch
        indices=order[offset*effective:(offset+1)*effective];model.train();optimizer.zero_grad(set_to_none=True)
        total_targets=sum(sum(label!=-100 for label in encoded[i]['labels']) for i in indices)
        train_loss=0.0
        contrast_count=sum(contrasts[i] is not None for i in indices)
        for start in range(0,len(indices),batch_size):
            subset=indices[start:start+batch_size]
            x,y=batch([encoded[i] for i in subset]);logits,loss=model(x,y)
            if not torch.isfinite(loss):raise ValueError('Non-finite training loss')
            weight=int(y.ne(-100).sum())/total_targets
            objective=loss*weight
            if contrast_count:
                positions=[contrasts[i] for i in subset]
                share=sum(p is not None for p in positions)/contrast_count
                if share:
                    pair_loss=sequence_contrast_loss(model,logits,positions,pad)[0] if field_objective else contrast_loss(logits,positions)
                    objective=objective+0.25*share*pair_loss
            objective.backward()
            train_loss+=float(objective.detach())
        torch.nn.utils.clip_grad_norm_(model.parameters(),policy.gradient_clip,error_if_nonfinite=True)
        optimizer.step();scheduler.step();step+=1
        if step%policy.eval_every and step!=total_steps:continue
        model.eval();loss_sum=0.0;tokens=0
        with torch.inference_mode():
            for start in range(0,len(validation),batch_size):
                x,y=batch([encode_sft(r,tok,cfg.context_length) for r in validation[start:start+batch_size]])
                _,loss=model(x,y);n=int(y.ne(-100).sum());loss_sum+=float(loss)*n;tokens+=n
        val_loss=loss_sum/tokens
        if not math.isfinite(val_loss):raise ValueError('Non-finite validation loss')
        best_loss=min(best_loss,val_loss);metrics=generate_metrics(model,tok,validation,device,policy.generation_budget)
        decision=monitor.observe(metrics,step);stop=decision['stop']
        payload={'signature':signature,'model':model.state_dict(),'optimizer':optimizer.state_dict(),'scheduler':scheduler.state_dict(),
                 'step':step,'best':best_loss,'baseline_metrics':baseline,'generation_metrics':metrics,'early_stop':monitor.state,
                 'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all() if device=='cuda' else []}
        temp=out/'latest.pt.tmp';torch.save(payload,temp);os.replace(temp,latest)
        if decision['improved']:copy_atomic(latest,out/'best.pt')
        record={'step':step,'epoch':step/steps_per_epoch,'max_epochs':policy.max_epochs,'effective_batch_size':effective,
                'learning_rate':optimizer.param_groups[0]['lr'],'train_loss':train_loss,'validation_loss':val_loss,
                'conditional_perplexity':math.exp(min(val_loss,700)),'metrics':metrics,'selection':decision,'test_used':False}
        with (out/'metrics.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(record,ensure_ascii=False)+'\n')
        print(json.dumps(record,ensure_ascii=False),flush=True)
    result={'status':'early_stopped' if stop else 'completed','steps':step,'epoch':step/steps_per_epoch,
            'selected':'candidate' if monitor.state['best_step'] else 'parent','selected_checkpoint':str(out/'best.pt'),
            'parent_sha256':signature['parent'],'monitor':'grounded_focus_passes' if 'grounded_focus_passes' in baseline else 'paragraph_answer_token_f1',
            'early_stop':monitor.state,
            'policy':policy.to_dict(),'test_used':False,'limitation':'Lexical metrics do not certify semantic correctness; inspect paragraph answers and factual claims.'}
    (out/'selection.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result
