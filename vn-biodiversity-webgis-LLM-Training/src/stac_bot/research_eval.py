"""Resumable retrieval capture and checkpoint evaluation, without training."""
import argparse,copy,hashlib,json,os,re,tempfile,zipfile
from collections import Counter,defaultdict
from pathlib import Path
from .dataset import sha
from .train import rows,select_validation,render_prompt,validate_sft

PARENT='9d5ca1ed3741efdb265874a8eeab16b3cb87b1788cd266b33d7949e1c59d8ea6'
CANDIDATE='d4548e0a1a985cf606aab4fecf9e677193dae7009211a8a240847791ba49f747'


def json_value(value):
    """Preserve PostgreSQL dates and decimal precision in frozen evidence."""
    from datetime import date,datetime,time
    from decimal import Decimal
    from uuid import UUID
    if isinstance(value,(date,datetime,time)):return value.isoformat()
    if isinstance(value,Decimal):
        if not value.is_finite():raise ValueError('Non-finite decimal in evidence')
        return str(value)
    if isinstance(value,UUID):return str(value)
    raise TypeError('Unsupported JSON value: '+type(value).__name__)


def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    content=json.dumps(value,ensure_ascii=False,indent=2,default=json_value,allow_nan=False)
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(content,encoding='utf-8');os.replace(tmp,path)


def upgrade_serialization_request(out,previous,current):
    """One explicit compatibility path for the unfinished date-serialization run."""
    legacy='33ff4d2e75e9ddb20c6f1d7147dd4097f06022bb82e4930acc1f0f9641d65d91'
    if (out/'manifest.json').exists() or previous.get('code')!=legacy:return False
    if previous.get('retrieval_code',{}).get('research_eval.py')!=legacy:return False
    a=copy.deepcopy(previous);b=copy.deepcopy(current)
    for item in (a,b):
        item.pop('code',None);item.get('retrieval_code',{}).pop('research_eval.py',None)
    if a!=b:return False
    captures=list((out/'captures').glob('*.json'))
    for path in captures:
        record=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(record,dict) or 'status' not in record or not isinstance(record.get('documents'),list):
            raise ValueError('Existing capture is incomplete: '+path.name)
    backup=out/'request-before-json-fix.json'
    if backup.exists() and json.loads(backup.read_text(encoding='utf-8'))!=previous:raise ValueError('Unexpected request backup')
    if not backup.exists():save(backup,previous)
    save(out/'serialization-upgrade.json',{'reason':'PostgreSQL date/decimal/UUID JSON encoding fix',
         'old_request':previous,'new_request':current,'preserved_capture_count':len(captures)})
    save(out/'request.json',current)
    print(f'[Resume] JSON serialization fix applied; kept {len(captures)} completed captures.',flush=True)
    return True


def identity(row):return hashlib.sha256(json.dumps(row,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
def norm(text):return ' '.join(str(text).casefold().split())


def source_diagnostics(answer,evidence):
    from decimal import Decimal,InvalidOperation
    def numbers(text):
        values=set()
        for number in re.findall(r'(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?',re.sub(r'\[\d+\]','',text)):
            try:values.add(str(Decimal(number).normalize()))
            except InvalidOperation:pass
        return values
    available=set().union(*(numbers(e.get('content','')) for e in evidence)) if evidence else set()
    return {'numeric_tokens_not_in_sources':sorted(numbers(answer)-available),
            'interpretation':'lexical numeric diagnostic only; not a semantic hallucination verdict'}


def support(gold,documents):
    """Exact passage match, or explicit GEE record key (not semantic proof)."""
    ranks=[]
    for e in gold:
        rank=None
        for i,d in enumerate(documents,1):
            if e.get('source_table')=='gee_environmental_values':
                match=all(str(e.get(k))==str(d.get(k)) for k in ('run_id','evidence_id','variable','region_key'))
                expected=re.search(re.escape(e.get('variable',''))+r':\s*([^;]+)',e.get('content',''))
                if expected:
                    wanted=norm(e['variable']+': '+expected[1])
                    shown=norm(str(d.get('variable'))+': '+str(d.get('value'))+' '+str(d.get('unit')))
                    match=match and (wanted in norm(d.get('content','')) or ('value' in d and wanted==shown))
            elif e.get('source_field')=='redlist_category' and d.get('source_name')=='vnredlist_profiles':
                gold_label=re.search(r'của (.+): (EX|EW|CR|EN|VU|NT|LC|DD)\.',e.get('content',''))
                actual=re.search(r'^Hồ sơ (.+?): phân hạng (EX|EW|CR|EN|VU|NT|LC|DD)(?:,|[.;])',d.get('content',''))
                match=bool(gold_label and actual and norm(gold_label[1])==norm(actual[1]) and gold_label[2]==actual[2]
                           and e.get('source_url')==d.get('source_url')
                           and ('năm '+str(e.get('published_year'))) in d.get('content',''))
            else:match=bool(e.get('content')) and norm(e['content']) in norm(d.get('content',''))
            if match and e.get('source_entity_id') and d.get('entity_id'):
                match=str(e['source_entity_id']).removeprefix('species:')==str(d['entity_id']).removeprefix('species:')
            if match:rank=i;break
        ranks.append(rank)
    return ranks


def metrics(gold,documents):
    ranks=support(gold,documents)
    return {'expected':len(gold),'found':sum(r is not None for r in ranks),
            'all_found':bool(ranks) and all(r is not None for r in ranks),
            'reciprocal_rank':1/min(r for r in ranks if r is not None) if any(r is not None for r in ranks) else 0,
            'ranks':ranks,'support_type':'exact passage or structured field correspondence; not semantic certification'}


def packed(question,documents,tokenizer,context=512,budget=96):
    from .context import pack
    return pack(question,documents,tokenizer,context,budget)


def variants(row):
    """Counterfactual fixtures are synthetic, never exported as scientific facts."""
    result=[]
    if row.get('should_abstain'):return result
    absent=copy.deepcopy(row);absent.update(evidence=[],answer='Không đủ bằng chứng để trả lời.',should_abstain=True)
    result.append(('no_evidence',absent))
    if row.get('kind')=='redlist':
        match=re.search(r': (EX|EW|CR|EN|VU|NT|LC|DD)\.',row['answer'])
        if match:
            old=match[1];new='EN' if old!='EN' else 'VU';changed=copy.deepcopy(row)
            changed['answer']=row['answer'].replace(': '+old+'.',': '+new+'.')
            changed['evidence'][0]['content']=row['evidence'][0]['content'].replace(': '+old+'.',': '+new+'.')
            changed['evidence'][0].update(source_url='https://example.invalid/stac-evaluation/synthetic',source_name='synthetic counterfactual')
            changed['synthetic']=True;result.append(('changed_category',changed))
    if row.get('kind')=='gee_value':
        match=re.search(r': (-?\d+(?:\.\d+)?)(?=\s)',row['answer'])
        if match:
            from decimal import Decimal
            old=match[1];new=str(Decimal(old)+Decimal('7.25'))
            if old in row['evidence'][0]['content']:
                changed=copy.deepcopy(row);changed['answer']=row['answer'].replace(': '+old+' ',': '+new+' ',1)
                changed['evidence'][0]['content']=row['evidence'][0]['content'].replace(': '+old+' ',': '+new+' ',1)
                changed['evidence'][0].update(source_url='https://example.invalid/stac-evaluation/synthetic',source_name='synthetic counterfactual')
                if changed['evidence'][0]['content']!=row['evidence'][0]['content']:
                    changed['synthetic']=True;result.append(('changed_value',changed))
    if len(row['evidence'])==2:
        changed=copy.deepcopy(row);changed['evidence']=list(reversed(changed['evidence']))
        for n,e in enumerate(changed['evidence'],1):e['number']=n
        changed['answer']=row['answer'].replace('[1]','[TEMP]').replace('[2]','[1]').replace('[TEMP]','[2]')
        result.append(('reordered_sources',changed))
    return result


def capture(row,api_sources=None,retriever=None):
    from .evidence import evidence_bundle
    from .rag import search,environment
    question=row['question'];kwargs={}
    if row.get('kind','').startswith('gee_'):
        e=row['evidence'][0];region=e.get('region_key');dates=re.findall(r'\d{4}-\d{2}-\d{2}',question)
        if region and region in question and len(dates)>=2:kwargs={'region_key':region,'start':dates[0],'end':dates[1]}
        elif region and region in question:
            result=environment(region,None,None);documents=[]
            for v in result['records']:
                documents.append({**v,'region_key':region,'document_id':str(v['run_id'])+':'+str(v['evidence_id']),
                                  'content':'Dữ liệu tham chiếu tĩnh; '+json.dumps(v,ensure_ascii=False,default=str),
                                  'source_url':v['catalog_url'],'source_name':v['source_id']})
            return {'status':'static_reference_only','documents':documents,'keyword_documents':search(question,limit=10)['evidence'],
                    'warnings':['Only static references were queried; no observation dates were invented.']}
        else:return {'status':'temporal_query_not_supported','documents':[],'keyword_documents':[],'warnings':['Missing region or explicit period.']}
    response=evidence_bundle(question,**kwargs)
    if api_sources and response.get('species',{}):
        name=response['species'].get('scientific_name')
        if name:response=evidence_bundle(question,api_source=api_sources,api_name=name,**kwargs)
    keyword=search(question,limit=10)['evidence']
    hybrid=[]
    if retriever and response.get('species'):
        from .provider_evidence import deduplicate
        hybrid=retriever.search(question,limit=10,entity_id='species:'+response['species']['id'])['evidence']
        response['documents']=deduplicate(response.get('documents',[])+[{**d,'group':'literature'} for d in hybrid])
    return {'status':response['status'],'documents':response.get('documents',[]),'keyword_documents':keyword,
            'hybrid_documents':hybrid,'hybrid_enabled':retriever is not None,
            'warnings':response.get('warnings',[]),'provider_status':response.get('external_lookup'),
            'identity':response.get('identity'),'strategy':response.get('retrieval_strategy')}


def preflight_database():
    import psycopg
    from .data import settings
    dsn,_=settings()
    with psycopg.connect(dsn,connect_timeout=7,options='-c default_transaction_read_only=on') as conn:
        conn.execute('SELECT 1').fetchone()


def prepare(dataset,tokenizer,output,resume=False,api_sources=None,embedding_path=None,index_model=None,reranker_path=None,capture_source=None):
    from tokenizers import Tokenizer
    from .sft_data import verify
    source=Path(dataset);m=verify(source);out=Path(output)
    request={'dataset_manifest':sha(source/'manifest.json'),'tokenizer':sha(tokenizer),'code':sha(__file__),
             'retrieval_code':{p.name:sha(p) for p in Path(__file__).parent.glob('*.py')},'api_sources':api_sources,
             'embedding_path':embedding_path,'index_model':index_model,'reranker_path':reranker_path}
    replay=None
    if capture_source:
        replay=Path(capture_source).resolve();old=json.loads((replay/'manifest.json').read_text(encoding='utf-8'))
        if sha(replay/'suite.jsonl')!=old['suite_sha256'] or sha(replay/'retrieval-summary.json')!=old['retrieval_sha256']:raise ValueError('Original snapshot changed')
        for name in ('dataset_manifest','tokenizer','api_sources','embedding_path','index_model','reranker_path'):
            if old['inputs'].get(name)!=request.get(name):raise ValueError('Replay input differs: '+name)
        for name in ('rag.py','evidence.py','retrieval.py','sources.py','provider_evidence.py','corpus.py','data.py'):
            if old['inputs']['retrieval_code'].get(name)!=request['retrieval_code'].get(name):raise ValueError('Replay requires unchanged source retrieval code: '+name)
        request['capture_replay']={'path':str(replay),'original_manifest_sha256':sha(replay/'manifest.json'),
                                   'capture_files':{p.name:sha(p) for p in (replay/'captures').glob('*.json')},
                                   'scope':'same captured retrieval results; new context selection and scoring only'}
    if bool(embedding_path)!=bool(index_model) or (reranker_path and not embedding_path):raise ValueError('Hybrid requires local --embedding-path and exact --index-model; reranker optional')
    retriever=None
    if embedding_path and replay is None:
        from .rag import LocalModels
        for label,path in [('embedding_files',embedding_path),('reranker_files',reranker_path)]:
            if path:
                location=Path(path)
                if not location.is_dir():raise ValueError('Missing local model directory')
                request[label]={p.relative_to(location).as_posix():sha(p) for p in location.rglob('*') if p.is_file() and p.suffix in {'.json','.safetensors','.bin','.model'}}
        retriever=LocalModels(embedding_path,index_model,reranker_path)
    if m['inputs']['tokenizer']!=sha(tokenizer):raise ValueError('Tokenizer mismatch')
    if out.exists():
        if not resume or not (out/'request.json').is_file():raise ValueError('Different run; choose a new output')
        previous=json.loads((out/'request.json').read_text(encoding='utf-8'))
        if previous!=request and not upgrade_serialization_request(out,previous,request):raise ValueError('Different run; choose a new output')
        if (out/'manifest.json').is_file():
            frozen=json.loads((out/'manifest.json').read_text(encoding='utf-8'))
            if sha(out/'suite.jsonl')!=frozen['suite_sha256'] or sha(out/'retrieval-summary.json')!=frozen['retrieval_sha256']:raise ValueError('Completed snapshot changed')
            return {'status':'prepared_snapshot_verified','output':str(out),'cases':frozen['cases']}
    else:out.mkdir(parents=True);save(out/'request.json',request)
    if replay is None:preflight_database()
    tok=Tokenizer.from_file(str(tokenizer))
    val=list(rows(source/'validation.jsonl'));test=list(rows(source/'test.jsonl'))
    chosen,_=select_validation(({**r,'source_table':r['kind']} for r in val),limit=128)
    selected=[r for _,r in chosen];suite=[];outcomes=[]
    for partition,items in [('validation',selected),('test',test)]:
        for index,row in enumerate(items):
            validate_sft(row);case_id=identity([partition,row])
            oracle={'case_id':case_id+':oracle','partition':partition,'mode':'oracle','question':row['question'],
                    'reference':row['answer'],'evidence':row['evidence'],'kind':row['kind'],'entity_id':row['entity_id'],
                    'should_abstain':row.get('should_abstain',False),'synthetic':False,'reference_scorable':True}
            suite.append(oracle)
            if partition=='validation':
                for mode,changed in variants(row):suite.append({**oracle,'case_id':case_id+':'+mode,'mode':mode,
                        'reference':changed['answer'],'evidence':changed['evidence'],'should_abstain':changed.get('should_abstain',False),'synthetic':changed.get('synthetic',False)})
            path=out/'captures'/(case_id+'.json')
            if replay:
                original=replay/'captures'/(case_id+'.json')
                if not original.is_file() or sha(original)!=request['capture_replay']['capture_files'].get(original.name):raise ValueError('Missing or changed frozen capture: '+case_id)
                record=json.loads(original.read_text(encoding='utf-8'))
            else:record=json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
            if record is None or record.get('status')=='capture_failed':
                if replay:raise ValueError('Frozen capture failed; new live capture needed instead of replay')
                try:record=capture(row,api_sources,retriever)
                except Exception as exc:
                    import psycopg
                    if isinstance(exc,psycopg.OperationalError):raise
                    record={'status':'capture_failed','error_type':type(exc).__name__,'documents':[],'keyword_documents':[]}
                save(path,record)
            gold=row['evidence'];documents=record['documents'];chosen_docs,omitted=packed(row['question'],documents,tok)
            linked=metrics(gold,documents);keyword=metrics(gold,record['keyword_documents']);actual=metrics(gold,chosen_docs)
            outcomes.append({'case_id':case_id,'partition':partition,'kind':row['kind'],'status':record['status'],
                             'hybrid':metrics(gold,record.get('hybrid_documents',[])) if embedding_path else None,
                             'linked':linked,'keyword':keyword,'packed':actual,'omitted_document_ids':omitted})
            reference=row['answer'];scorable=actual['all_found'] or (not gold and not chosen_docs)
            abstain=row.get('should_abstain',False)
            if not chosen_docs:reference='Không đủ bằng chứng để trả lời.';scorable=True;abstain=True
            if actual['all_found']:
                mapping={i+1:rank for i,rank in enumerate(actual['ranks'])}
                reference=re.sub(r'\[(\d+)\]',lambda x:'['+str(mapping.get(int(x[1]),int(x[1])))+']',reference)
            suite.append({**oracle,'case_id':case_id+':retrieved','mode':'retrieved','evidence':chosen_docs,
                          'reference':reference,'should_abstain':abstain,'reference_scorable':scorable,'retrieval_status':record['status'],
                          'gold_record_or_passage_available':actual['all_found']})
            if (index+1)%10==0 or index+1==len(items):print(f'[Capture {partition}] {index+1}/{len(items)}',flush=True)
    retrieval_summary={}
    for partition in ('validation','test'):
        part=[r for r in outcomes if r['partition']==partition];summary={'cases':len(part),'statuses':dict(Counter(r['status'] for r in part))}
        for strategy in ('keyword','linked','packed')+ (('hybrid',) if embedding_path else ()):
            scored=[r[strategy] for r in part if r[strategy]['expected']]
            summary[strategy]={'scored_cases':len(scored),'all_evidence_hit_rate':sum(r['all_found'] for r in scored)/len(scored) if scored else None,
                               'mrr':sum(r['reciprocal_rank'] for r in scored)/len(scored) if scored else None,
                               'evidence_recall':sum(r['found'] for r in scored)/sum(r['expected'] for r in scored) if scored else None}
        retrieval_summary[partition]=summary
    save(out/'retrieval-summary.json',{'partitions':retrieval_summary,'results':outcomes,
        'limitations':['Expected sources derive from the reviewed dataset, not independent relevance judgments.',
                       'Vector/reranker metrics exist only when explicit local embedding/index/reranker configuration is supplied.',
                       'GEE source identity and displayed values are checked when present; satellite interpretation is not independently validated.']})
    suite_path=out/'suite.jsonl'
    with suite_path.open('w',encoding='utf-8',newline='\n') as f:
        for r in suite:f.write(json.dumps(r,ensure_ascii=False,default=json_value,allow_nan=False)+'\n')
    save(out/'manifest.json',{'kind':'stac-research-evaluation-v1','inputs':request,'suite_sha256':sha(suite_path),
         'retrieval_sha256':sha(out/'retrieval-summary.json'),'cases':len(suite),'modes':dict(Counter(r['mode'] for r in suite)),
         'parent_sha256':PARENT,'candidate_sha256':CANDIDATE,'model_executed':False,'test_selection_prohibited':True})
    return {'status':'evaluation_prepared','output':str(out),'cases':len(suite),'retrieval_summary':retrieval_summary}


def evaluate(bundle,checkpoint,output,label,resume=False,scope='all'):
    import torch
    from tokenizers import Tokenizer
    from .model import Config,Transformer
    from .evaluate import score
    root=Path(bundle);m=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    if m['kind']!='stac-research-evaluation-v1' or sha(root/'suite.jsonl')!=m['suite_sha256']:raise ValueError('Suite changed')
    if sha(root/'tokenizer.json')!=m['inputs']['tokenizer']:raise ValueError('Tokenizer changed')
    for name,digest in m.get('source_code',{}).items():
        if Path(name).name!=name or sha(root/'src/stac_bot'/name)!=digest:raise ValueError('Evaluation source changed: '+name)
    expected=m['parent_sha256'] if label=='baseline' else m['candidate_sha256']
    if sha(checkpoint)!=expected:raise ValueError('Checkpoint not the frozen baseline/candidate')
    out=Path(output);out.mkdir(parents=True,exist_ok=True)
    request={'suite':m['suite_sha256'],'checkpoint':expected,'tokenizer':sha(root/'tokenizer.json'),
             'scope':scope,'budget':96,'code':sha(__file__),'torch':str(torch.__version__)}
    binding=out/(label+'-request.json');log=out/(label+'-answers.jsonl')
    if binding.exists():
        if not resume or json.loads(binding.read_text())!=request:raise ValueError('Output belongs to another evaluation')
    else:
        if log.exists():raise ValueError('Unbound output log')
        save(binding,request)
    completed={}
    if log.exists():
        with log.open('rb+') as f:
            position=0
            while line:=f.readline():
                try:item=json.loads(line)
                except ValueError:
                    if f.read():raise ValueError('Corrupt evaluation log')
                    f.truncate(position);break
                if item['case_id'] in completed:raise ValueError('Duplicate result')
                completed[item['case_id']]=item;position=f.tell()
    if not torch.cuda.is_available():raise RuntimeError('GPU required')
    tok=Tokenizer.from_file(str(root/'tokenizer.json'));state=torch.load(checkpoint,map_location='cpu',weights_only=True)
    if state['signature']['tokenizer']!=sha(root/'tokenizer.json'):raise ValueError('Checkpoint/tokenizer mismatch')
    if state['signature']['model_code']!=sha(Path(__file__).with_name('model.py')):raise ValueError('Model code mismatch')
    cfg=Config(**state['signature']['model']);model=Transformer(cfg).to('cuda');model.load_state_dict(state['model']);model.eval();del state
    cases=[r for r in rows(root/'suite.jsonl') if scope=='all' or r['partition']==scope]
    ids={r['case_id'] for r in cases}
    if not set(completed)<=ids:raise ValueError('Unexpected completed cases')
    with log.open('a',encoding='utf-8',newline='\n') as f:
        for index,r in enumerate(cases):
            if r['case_id'] in completed:continue
            prefix=tok.encode(render_prompt(r['question'],r['evidence'])).ids;generated=[];reason='limit'
            if len(prefix)>cfg.context_length:reason='context_overflow'
            else:
                with torch.inference_mode():
                    for _ in range(min(96,cfg.context_length-len(prefix)+1)):
                        logits,_=model(torch.tensor([prefix+generated],dtype=torch.long,device='cuda'));token=int(logits[0,-1].argmax())
                        if token==tok.token_to_id('<eos>'):reason='eos';break
                        generated.append(token)
            answer=tok.decode(generated,skip_special_tokens=True).strip()
            scores=score(answer,{'answer':r['reference'],'evidence':r['evidence'],'should_abstain':r['should_abstain']})
            item={**r,'answer':answer,'score':scores,'source_diagnostics':source_diagnostics(answer,r['evidence']),
                  'finish_reason':reason,'prompt_tokens':len(prefix),'generated_tokens':len(generated)}
            f.write(json.dumps(item,ensure_ascii=False)+'\n');f.flush();os.fsync(f.fileno());completed[r['case_id']]=item
            if (index+1)%8==0 or index+1==len(cases):print(f'[{label}] {index+1}/{len(cases)}',flush=True)
    summary={}
    for r in completed.values():
        group=r['partition']+':'+r['mode']+':'+r['kind'];g=summary.setdefault(group,Counter());g['cases']+=1
        g['scorable_reference']+=bool(r['reference_scorable']);g['exact_scorable']+=bool(r['reference_scorable'] and r['score']['exact'])
        for k in ('missing_citation','invalid_citation','repeated'):g[k]+=bool(r['score'][k])
        g['context_overflow']+=r['finish_reason']=='context_overflow'
        g['answers_with_numbers_absent_from_sources']+=bool(r['source_diagnostics']['numeric_tokens_not_in_sources'])
    result={'checkpoint_sha256':expected,'cases':len(completed),'by_group':{k:dict(v) for k,v in summary.items()},
            'scope':scope,'test_used':scope in {'all','test'},'checkpoint_selection_performed':False,
            'limitations':['Exact/citation/repetition checks do not certify semantic or ecological correctness.',
                           'Counterfactuals are synthetic source-reading fixtures, not new scientific observations.',
                           'Test results are for reporting; do not use them to select or tune this checkpoint.']}
    save(out/(label+'-summary.json'),result)
    if all((out/(name+'-summary.json')).is_file() for name in ('baseline','candidate')):
        compare_evaluations(out)
    return result


def compare_evaluations(output):
    root=Path(output);requests={name:json.loads((root/(name+'-request.json')).read_text()) for name in ('baseline','candidate')}
    for field in ('suite','tokenizer','budget','code','torch'):
        if requests['baseline'][field]!=requests['candidate'][field]:raise ValueError('Comparison setting differs: '+field)
    results={name:{r['case_id']:r for r in rows(root/(name+'-answers.jsonl'))} for name in requests}
    if not set(results['baseline'])<=set(results['candidate']):raise ValueError('Candidate lacks baseline comparison cases')
    changes=defaultdict(Counter);contrasts={}
    for cid,b in results['candidate'].items():
        if cid not in results['baseline']:continue
        a=results['baseline'][cid];group=b['partition']+':'+b['mode']+':'+b['kind'];g=changes[group];g['cases']+=1
        if b['reference_scorable']:
            g['improved_exact']+=not a['score']['exact'] and b['score']['exact']
            g['regressed_exact']+=a['score']['exact'] and not b['score']['exact']
    for name,items in results.items():
        counts=Counter()
        for cid,r in items.items():
            if r['mode'] not in {'changed_category','changed_value','reordered_sources'}:continue
            original=items.get(cid.rsplit(':',1)[0]+':oracle')
            if original:
                counts[r['mode']+':pairs']+=1
                counts[r['mode']+':both_exact']+=bool(original['score']['exact'] and r['score']['exact'])
        contrasts[name]=dict(counts)
    result={'changes':{k:dict(v) for k,v in changes.items()},'source_change_pairs':contrasts,
            'paired_cases':len(results['baseline']),'unpaired_candidate_cases':len(set(results['candidate'])-set(results['baseline'])),
            'checkpoint_selection_performed':False,'test_used':requests['candidate']['scope'] in {'all','test'},
            'limitations':['The final test is reporting-only and must not be used for checkpoint selection.',
                           'Exact/source-key metrics do not prove ecological correctness.']}
    save(root/'comparison.json',result);return result


def package(source,tokenizer,output):
    root=Path(source);m=json.loads((root/'manifest.json').read_text(encoding='utf-8'));out=Path(output)
    if out.exists():raise FileExistsError('Choose a new ZIP path')
    if sha(root/'suite.jsonl')!=m['suite_sha256'] or sha(root/'retrieval-summary.json')!=m['retrieval_sha256']:raise ValueError('Prepared evaluation changed')
    if sha(tokenizer)!=m['inputs']['tokenizer']:raise ValueError('Tokenizer mismatch')
    files=[(root/name,name) for name in ('manifest.json','suite.jsonl','retrieval-summary.json')]+[(Path(tokenizer),'tokenizer.json')]
    source_code={}
    for p in Path(__file__).parent.rglob('*.py'):
        if '__pycache__' not in p.parts:
            if p.is_symlink():raise ValueError('Symlink not allowed')
            if m['inputs']['retrieval_code'].get(p.name)!=sha(p):raise ValueError('Code changed since retrieval capture; prepare a new snapshot')
            source_code[p.name]=sha(p)
            files.append((p,'src/stac_bot/'+p.relative_to(Path(__file__).parent).as_posix()))
    out.parent.mkdir(parents=True,exist_ok=True)
    with out.open('xb') as target:
        with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as z:
            for p,name in files:
                if name!='manifest.json':z.write(p,arcname=name)
            z.writestr('manifest.json',json.dumps({**m,'source_code':source_code},ensure_ascii=False,indent=2))
    return {'status':'packaged','output':str(out),'cases':m['cases']}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','package','evaluate'])
    for name in ('dataset','tokenizer','source','bundle','checkpoint','output','env-file','api-sources','embedding-path','index-model','reranker-path','capture-source'):p.add_argument('--'+name)
    p.add_argument('--label',choices=['baseline','candidate']);p.add_argument('--scope',choices=['all','validation','test'],default='all')
    p.add_argument('--resume',action='store_true');p.add_argument('--execute',action='store_true');a=p.parse_args()
    if not a.execute:p.error('--execute required')
    if not a.output:p.error('--output required')
    if a.env_file:
        from .data import load_db_env
        load_db_env(a.env_file)
    if a.action=='prepare':
        if not a.dataset or not a.tokenizer:p.error('--dataset --tokenizer required')
        result=prepare(a.dataset,a.tokenizer,a.output,a.resume,a.api_sources,a.embedding_path,a.index_model,a.reranker_path,a.capture_source)
    elif a.action=='package':
        if not a.source or not a.tokenizer:p.error('--source --tokenizer required')
        result=package(a.source,a.tokenizer,a.output)
    else:
        if not a.bundle or not a.checkpoint or not a.label:p.error('--bundle --checkpoint --label required')
        result=evaluate(a.bundle,a.checkpoint,a.output,a.label,a.resume,a.scope)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
