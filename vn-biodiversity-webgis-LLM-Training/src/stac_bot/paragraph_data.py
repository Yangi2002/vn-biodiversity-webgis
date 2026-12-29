"""Prepare source-bound paragraph QA. No model, optimizer, GPU or packaging execution."""
import argparse,hashlib,json,re
from pathlib import Path
from collections import defaultdict,Counter
from .dataset import sha
from .train import encode_sft,rows
from .cleaning import field_text,strip_noise

PARENT='d4548e0a1a985cf606aab4fecf9e677193dae7009211a8a240847791ba49f747'
FIELDS=('dac_diem_nhan_dang','sinh_hoc_sinh_thai','phan_bo','tinh_trang','bien_phap_bao_ve')


def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def paragraph_candidate(records,tokenizer,*,structured=False):
    by_field={r['field']:r for r in records if r.get('field') in FIELDS}
    if not by_field:return None
    own=next(iter(by_field.values()));name=own.get('common_name');scientific=own.get('scientific_name')
    if not name or not scientific or not own.get('source_url'):return None
    if structured and not all(field in by_field for field in FIELDS[:2]):return None
    ev=[{'number':1,'content':f'Tên Việt Nam: {name}; tên khoa học: {scientific}.',
         'source_url':own['source_url'],'source_entity_id':own['entity_id'],'source_field':'identity',
         'identity_fields':{'common_name':name,'scientific_name':scientific}}]
    paragraphs=[f'{name} có tên khoa học là {scientific}. [1]'];used=set()
    for field in FIELDS[:2] if structured else FIELDS:
        record=by_field.get(field)
        if not record or not record.get('source_url'):continue
        if structured and any(record.get(k)!=own.get(k) for k in ('entity_id','scientific_name','partition')):return None
        text=field_text(record['content'],field);sentences=[]
        for sentence in re.split(r'(?<=[.!?])\s+',text):
            if not sentence.endswith(('.','!','?')):continue
            if len(tokenizer.encode(' '.join(sentences+[sentence])).ids)>42:break
            if sentence.casefold() in used:continue
            sentences.append(sentence);used.add(sentence.casefold())
        if not sentences:continue
        excerpt=' '.join(sentences)
        ev.append({'number':len(ev)+1,'content':excerpt,'source_url':record['source_url'],
                   'source_entity_id':record['entity_id'],'source_field':field,
                   'source_content':record['content'],'source_content_sha256':hashlib.sha256(record['content'].encode()).hexdigest()})
        paragraphs.append(excerpt+f' [{len(ev)}]')
        if len(paragraphs)==4:break
    if len(paragraphs)<3:return None
    row={'entity_id':own['entity_id'],'partition':own['partition'],'kind':'paragraph_description',
         'question':f'Cho tôi thông tin về {name} ({scientific}). Viết thành các đoạn văn mô tả đặc điểm và sinh thái dựa trên bằng chứng.',
         'answer':'\n\n'.join(paragraphs),'evidence':ev,'should_abstain':False,
        'approved':True,'human_reviewed':False,'reviewer':'','review_method':'source_verification','source_verified':True}
    if structured:
        row['question']=f'Cho tôi thông tin về {name}.'
        row['prompt_style']='species_description_v2'
    row['example_id']='paragraph:'+digest(row)
    return row


def prepare(tokenizer_path,output,resume=False,replay=None,*,source_snapshot=None):
    from tokenizers import Tokenizer
    from .corpus import stream_species
    from .quality import SFTPolicy
    root=Path(output);tokenizer=Tokenizer.from_file(str(tokenizer_path))
    binding={'tokenizer_sha256':sha(tokenizer_path),'builder_sha256':sha(__file__),
             'cleaning_sha256':sha(Path(__file__).with_name('cleaning.py')),'parent_sha256':PARENT,
             'replay_path':str(Path(replay).resolve()) if replay else None,
             'replay_files':{p:sha(Path(replay)/(p+'.jsonl')) for p in ('train','validation','test')} if replay else {}}
    structured=source_snapshot is not None
    if structured:
        binding.update(prompt_style='species_description_v2',source_snapshot_sha256=sha(source_snapshot),
                       prompt_sha256=sha(Path(__file__).with_name('species_prompt.py')))
    if (root/'manifest.json').exists():
        m=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
        if not resume or m['inputs']!=binding:raise ValueError('Output/config differs; use a new output')
        verify(root,tokenizer_path);return {'status':'resumed_verified','counts':m['counts']}
    root.mkdir(parents=True,exist_ok=True)
    request=root/'request.json'
    if request.exists():
        if not resume or json.loads(request.read_text(encoding='utf-8'))!=binding:raise ValueError('Incomplete run belongs to another recipe')
    else:request.write_text(json.dumps(binding,indent=2),encoding='utf-8')
    cache=root/'source-snapshot.jsonl'
    if not cache.exists():
        temp=cache.with_suffix('.tmp')
        if structured:
            import shutil
            shutil.copyfile(source_snapshot,temp)
        else:
            with temp.open('w',encoding='utf-8',newline='\n') as f:
                for r in stream_species():f.write(json.dumps(r,ensure_ascii=False)+'\n')
        temp.replace(cache)
    if structured and sha(cache)!=binding['source_snapshot_sha256']:raise ValueError('Source snapshot changed')
    grouped=defaultdict(list)
    for r in rows(cache):grouped[r['entity_id']].append(r)
    built=[];reasons=Counter()
    for records in grouped.values():
        row=paragraph_candidate(records,tokenizer,structured=structured)
        if row is None:reasons['insufficient_source_sentences_or_url']+=1;continue
        receipt={'example_id':row['example_id'],'method':'literal source sentences and identity fields, paragraph formatting only'}
        row['source_review']={'audit_sha256':digest(receipt),'example_id':row['example_id']}
        try:encode_sft(row,tokenizer,512)
        except ValueError:reasons['context_overflow']+=1;continue
        if structured:
            from .train import sft_prompt
            from .quality import paragraph_quality
            if not paragraph_quality(row['answer'],row)['passed']:reasons['paragraph_target_failed_quality']+=1;continue
            if len(tokenizer.encode(sft_prompt(row)).ids)+192>512:reasons['generation_context_overflow']+=1;continue
        if len(tokenizer.encode(row['answer']).ids)>192:reasons['answer_budget']+=1;continue
        built.append(row)
    # Rehearse source-reading/Red List/GEE/refusal skills from the original partitions.
    if replay:
        paragraph_counts=Counter(r['partition'] for r in built)
        for part in ('train','validation','test'):
            pools=defaultdict(list)
            for row in rows(Path(replay)/(part+'.jsonl')):
                if any(strip_noise(e['content'])!=e['content'] or field_text(e['content'],e.get('source_field',''))!=e['content'] for e in row['evidence']):
                    reasons['noisy_replay_source']+=1;continue
                pools[row.get('kind','unknown')].append(row)
            selected=0
            for bucket in pools.values():bucket.sort(key=digest)
            while selected<paragraph_counts[part] and any(pools.values()):
                for kind in sorted(pools):
                    if not pools[kind] or selected>=paragraph_counts[part]:continue
                    row=pools[kind].pop(0)
                    built.append({**row,'replay_source_sha256':digest(row)});selected+=1
    roles=defaultdict(set)
    for r in built:
        for e in r['evidence']:roles[' '.join(e['content'].casefold().split())].add(r['partition'])
    kept=[]
    for r in built:
        if any(len(roles[' '.join(e['content'].casefold().split())])>1 for e in r['evidence']):reasons['cross_partition_evidence']+=1
        else:kept.append(r)
    for part in ('train','validation','test'):
        with (root/(part+'.jsonl')).open('w',encoding='utf-8',newline='\n') as f:
            for r in kept:
                if r['partition']==part:f.write(json.dumps(r,ensure_ascii=False)+'\n')
    m={'kind':'stac-paragraph-sft-v1','inputs':binding,'counts':dict(Counter(r['partition'] for r in kept)),
       'excluded':dict(reasons),'files_sha256':{p:sha(root/p) for p in ('train.jsonl','validation.jsonl','test.jsonl','source-snapshot.jsonl')},
       'intended_parent_checkpoint_sha256':PARENT,'training_ready':False,'approval_basis':'machine source verification; no independent ecological certification',
       'training_policy':SFTPolicy().to_dict(),'training_executed':False,'packaged':False}
    (root/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'status':'paragraph_candidates_prepared','counts':m['counts'],'excluded':m['excluded'],'training_ready':False}


def verify(output,tokenizer_path):
    from tokenizers import Tokenizer
    root=Path(output);m=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    if sha(tokenizer_path)!=m['inputs']['tokenizer_sha256']:raise ValueError('Tokenizer changed')
    structured=m['inputs'].get('prompt_style')=='species_description_v2'
    if structured and m['inputs']['prompt_sha256']!=sha(Path(__file__).with_name('species_prompt.py')):
        raise ValueError('Paragraph prompt changed')
    for name,d in m['files_sha256'].items():
        if Path(name).name!=name or sha(root/name)!=d:raise ValueError('Snapshot changed: '+name)
    tok=Tokenizer.from_file(str(tokenizer_path));live=defaultdict(list)
    for r in rows(root/'source-snapshot.jsonl'):live[r['entity_id']].append(r)
    replay={}
    if m['inputs'].get('replay_path'):
        rp=Path(m['inputs']['replay_path'])
        for part,d in m['inputs']['replay_files'].items():
            if sha(rp/(part+'.jsonl'))!=d:raise ValueError('Replay snapshot changed')
            for r in rows(rp/(part+'.jsonl')):replay[digest(r)]=r
    observed=Counter();entities=defaultdict(set);contents=defaultdict(set)
    for part in ('train','validation','test'):
        for row in rows(root/(part+'.jsonl')):
            encode_sft(row,tok,512)
            if tok.decode(tok.encode(row['answer']).ids,skip_special_tokens=False)!=row['answer']:raise ValueError('Tokenizer roundtrip failed')
            if row.get('kind')=='paragraph_description':
                if len(row['answer'].split('\n\n'))<3:raise ValueError('Missing paragraph targets')
                expected=paragraph_candidate(live[row['entity_id']],tok,structured=structured)
            else:expected=replay.get(row.get('replay_source_sha256'))
            if not expected or any(row.get(k)!=expected.get(k) for k in ('answer','question','evidence','example_id','partition','prompt_style')):raise ValueError('QA/source mismatch')
            entities[row['entity_id']].add(part)
            for e in row['evidence']:contents[' '.join(e['content'].casefold().split())].add(part)
            observed[part]+=1
    if any(len(v)>1 for v in list(entities.values())+list(contents.values())):raise ValueError('Partition leakage')
    if not all(observed[p]>0 for p in ('train','validation','test')):raise ValueError('All partitions must be nonempty')
    m['training_ready']=True;m['counts']=dict(observed)
    (root/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'status':'paragraph_source_verified','counts':dict(observed),'training_ready':True,'human_reviewed':False,'training_executed':False}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','verify'])
    p.add_argument('--tokenizer',required=True);p.add_argument('--output',required=True);p.add_argument('--env-file')
    p.add_argument('--replay',default='datasets/stac-sft-reviewed-v1')
    p.add_argument('--source-snapshot',help='Build the structured prompt recipe from a frozen scientific snapshot, offline')
    p.add_argument('--resume',action='store_true');p.add_argument('--execute',action='store_true');a=p.parse_args()
    if not a.execute:p.error('--execute required for local dataset writes')
    if a.env_file:
        from .data import load_db_env
        load_db_env(a.env_file)
    result=prepare(a.tokenizer,a.output,a.resume,a.replay,source_snapshot=a.source_snapshot) if a.action=='prepare' else verify(a.output,a.tokenizer)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
