"""Offline tokenizer/data/style audit, without model loading, training or packaging."""
import argparse,json,re,hashlib
from pathlib import Path
from collections import Counter
from .dataset import sha
from .train import rows,encode_sft
from .cleaning import strip_noise,field_text,physical_issue


def audit(dataset,tokenizer,output,resume=False):
    from tokenizers import Tokenizer
    root=Path(dataset);out=Path(output);tok=Tokenizer.from_file(str(tokenizer))
    binding={'dataset':str(root.resolve()),'files':{p:sha(root/(p+'.jsonl')) for p in ('train','validation','test')},
             'tokenizer':sha(tokenizer),'audit_code':sha(__file__),'cleaning_code':sha(Path(__file__).with_name('cleaning.py'))}
    if (out/'audit.json').exists():
        old=json.loads((out/'audit.json').read_text(encoding='utf-8'))
        if not resume or old['inputs']!=binding:raise ValueError('Audit inputs/code changed; choose a new output')
        if sha(out/'quarantine.jsonl')!=old['quarantine_sha256']:raise ValueError('Quarantine changed')
        return {'status':'audit_resumed_verified',**{k:old[k] for k in ('counts','tokenizer','training_ready_for_paragraph_sft')}}
    out.mkdir(parents=True,exist_ok=True);quarantine=[];parts={};categories=Counter()
    for part in ('train','validation','test'):
        count=Counter();lengths=[]
        for index,row in enumerate(rows(root/(part+'.jsonl')),1):
            count['rows']+=1;categories[row.get('kind','unknown')]+=1;answer=row['answer'];tokens=tok.encode(answer).ids;lengths.append(len(tokens))
            count['multiple_paragraph_answers']+=len([p for p in answer.split('\n\n') if p.strip()])>=2
            reasons=set()
            if tok.decode(tokens,skip_special_tokens=False)!=answer:reasons.add('tokenizer_roundtrip')
            if tok.token_to_id('<unk>') in tokens:reasons.add('unknown_token')
            try:encode_sft(row,tok,512)
            except ValueError as exc:reasons.add('invalid_sft_or_context: '+str(exc))
            for e in row.get('evidence',[]):
                text=e.get('content','');field=e.get('source_field') or ''
                if strip_noise(text)!=text:reasons.add('source_scrape_noise_or_unicode_cleanup')
                if field in {'dac_diem_nhan_dang','phan_bo'} and field_text(text,field)!=text:reasons.add('mixed_source_sections')
                if 'value' in e:
                    issue=physical_issue(e.get('variable',''),e['value'],e.get('unit',''))
                    if issue:reasons.add(issue)
            if reasons:
                count['quarantined_rows']+=1
                quarantine.append({'partition':part,'line':index,'example_id':row.get('example_id'),'entity_id':row['entity_id'],
                                   'reasons':sorted(reasons),'action':'review/fix source before reuse; frozen dataset unchanged'})
        lengths.sort();n=len(lengths)
        parts[part]={**dict(count),'answer_tokens':{'median':lengths[n//2] if n else 0,'p95':lengths[min(n-1,int(n*.95))] if n else 0,'max':max(lengths,default=0)}}
    probes=['Ba ba gai (Palea steindachneri) sống ở sông, suối.\n\nMai mềm, dài tới 430 mm. [1]',
            'NDVI: -0.125; lượng mưa: 125.75 mm; nhiệt độ: 27.3 °C.']
    probe_results=[{'roundtrip':tok.decode(tok.encode(p).ids,skip_special_tokens=False)==p,'unknown_tokens':tok.encode(p).ids.count(tok.token_to_id('<unk>'))} for p in probes]
    for name in ('<pad>','<unk>','<eos>'):
        if tok.token_to_id(name) is None:raise ValueError('Missing special token '+name)
    q=out/'quarantine.jsonl';q.write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in quarantine),encoding='utf-8')
    result={'inputs':binding,'counts':parts,'kinds':dict(categories),'quarantine_sha256':sha(q),
            'tokenizer':{'vocabulary':tok.get_vocab_size(),'special_ids':{n:tok.token_to_id(n) for n in ('<pad>','<unk>','<eos>')},'probes':probe_results},
            'training_ready_for_paragraph_sft':not quarantine and parts['train'].get('multiple_paragraph_answers',0)>0,
            'original_dataset_modified':False,'statistical_extremes_removed':False,'test_used_for_checkpoint_selection':False,
            'limitations':['Source/format audit, not independent ecological certification. Rare valid observations are not removed as statistical outliers.'],
            'training_executed':False,'packaged':False}
    (out/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'status':'offline_audit_complete',**{k:result[k] for k in ('counts','tokenizer','training_ready_for_paragraph_sft')}}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dataset',required=True);p.add_argument('--tokenizer',required=True);p.add_argument('--output',required=True);p.add_argument('--resume',action='store_true')
    a=p.parse_args();print(json.dumps(audit(a.dataset,a.tokenizer,a.output,a.resume),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
