"""Local service started explicitly after a native model is available."""
import os,hmac,threading,uuid,re
from contextlib import asynccontextmanager
from fastapi import FastAPI,Header,HTTPException,Depends
from pydantic import BaseModel,Field
from .map_context import MapPeriod, MapSelection, requests_latest_period, requests_linked_regions
from .presentation import display_intent, inherit_display


class Ask(BaseModel):
    map_selection:MapSelection|None=None
    question:str=Field(min_length=1,max_length=1000)
    region_key:str|None=None
    start:str|None=None
    end:str|None=None
    include_occurrences:bool=False
    source_table:str|None=None
    species_id:str|None=None
    fallback_source:str|None=None
    fallback_name:str|None=None
    place_reference:str|None=Field(default=None,max_length=250)
    decoding:str=Field(default='auto',pattern='^(auto|raw|controlled)$')
    visual_only:bool=False


class ConversationContext(BaseModel):
    entity_id:str|None=Field(default=None,max_length=250)
    map_selection:MapSelection|None=None
    period:MapPeriod|None=None
    place_reference:str|None=Field(default=None,max_length=250)
    presentation:dict[str,bool]|None=None


class InternalAsk(BaseModel):
    map_selection:MapSelection|None=None
    question:str=Field(min_length=1,max_length=1000)
    history:list[str]=Field(default_factory=list,max_length=6)
    entity_id:str|None=Field(default=None,max_length=250)
    region_key:str|None=Field(default=None,max_length=200)
    start:str|None=None
    end:str|None=None
    decoding:str=Field(default='auto',pattern='^(auto|raw|controlled)$')
    timeout_seconds:float=Field(default=540,ge=1,le=1800)
    conversation_context:ConversationContext|None=None
    clear_map:bool=False


def followup_question(question):
    return bool(re.search(
        r'\b(?:(?:loài|cây|con|vùng|tỉnh|xã) (?:này|đó)|của nó|chúng|điểm này|vùng khoanh|ở đó|'
        r'thì sao|ở đâu|ghi nhận|nhiệt độ|độ ẩm|lượng mưa|ndvi|nvdi|sinh cảnh|bảo tồn|phân bố|lớp phủ|mặt nước|công dụng|môi trường|khí hậu|sinh trưởng|phát triển|phổ biến|loài nào)\b', question, re.I
    ) and not re.search(r'\b(?:thông tin|giới thiệu|của|về)\s+(?:về\s+)?(?:loài|con|cây)\s+(?!này\b|đó\b)', question, re.I))


def identity():
    checkpoint=app.state.generator.checkpoint_sha256
    reader = getattr(app.state.generator, 'evidence_reader_sha256', None)
    return {'model_id':'stac-bot','model_kind':'native_transformer','native_checkpoint_sha256':checkpoint,
            'model_version': ('evidence-reader-v2-' + reader[:12]) if reader else ('native-sft-v1-' + checkpoint[:12]),
            **({'evidence_reader_sha256': reader} if reader else {}), 'experimental':True}


def profile_variants(documents,tokenizer):
    """Offer two source-verified supporting excerpts without removing the lead fact."""
    for doc in documents:
        lead=doc['content']
        original=doc.get('original_content','')
        candidates=[]
        if doc.get('source_field')!='identity':
            for sentence in re.split(r'(?<=[.!?])\s+(?=[^\d])',original):
                sentence=sentence.strip()
                if (sentence==lead or not sentence.endswith(('.', '!', '?')) or re.search(r'\[\d+\]',sentence)
                        or len(re.findall(r'\w+', sentence))<5 or len(tokenizer.encode(sentence).ids)>60):
                    continue
                candidates.append({**doc,'content':lead+' '+sentence})
                if len(candidates)==2:
                    break
        yield from candidates if len(candidates)==2 else [doc]


def internal_key(x_stac_key:str|None=Header(default=None)):
    expected=os.getenv('STAC_INTERNAL_KEY','')
    if len(expected)<32:raise HTTPException(status_code=503,detail='STAC_INTERNAL_KEY is not configured')
    if not x_stac_key or not hmac.compare_digest(x_stac_key,expected):raise HTTPException(status_code=401,detail='Invalid internal key')


@asynccontextmanager
async def lifespan(app):
    from .inference import Generator
    if os.environ.get('STAC_ENV_FILE'):
        from .data import load_db_env
        load_db_env(os.environ['STAC_ENV_FILE'])
    checkpoint=os.environ.get('STAC_CHECKPOINT');tokenizer=os.environ.get('STAC_TOKENIZER')
    if not checkpoint or not tokenizer:raise RuntimeError('Configure STAC_CHECKPOINT and STAC_TOKENIZER')
    app.state.generator=Generator(checkpoint,tokenizer,os.environ.get('STAC_DEVICE','cpu'))
    expected=os.getenv('STAC_EXPECTED_CHECKPOINT_SHA256')
    if expected and expected!=app.state.generator.checkpoint_sha256:raise RuntimeError('Expected checkpoint does not match loaded model')
    app.state.scoped_evidence=os.getenv('STAC_SCOPED_EVIDENCE')=='1'
    selector_path=os.getenv('STAC_SOURCE_SELECTOR')
    if selector_path:
        from .source_choice import load_selector
        app.state.generator.source_selector=load_selector(selector_path,app.state.generator,tokenizer)
    reader_path = os.getenv('STAC_EVIDENCE_READER')
    if reader_path:
        from .dataset import sha
        from .evidence_reader import load_reader
        reader_digest = sha(reader_path)
        expected_reader = os.getenv('STAC_EXPECTED_READER_SHA256')
        if expected_reader and expected_reader != reader_digest:
            raise RuntimeError('Expected Evidence Reader does not match loaded adapter')
        app.state.generator.evidence_reader = load_reader(reader_path, app.state.generator)
        app.state.generator.evidence_reader_sha256 = reader_digest
    app.state.request_lock=threading.Lock()
    yield


app=FastAPI(lifespan=lifespan)


@app.get('/health')
def health():
    return {'status':'ok','checkpoint_sha256':app.state.generator.checkpoint_sha256,**identity()}


@app.get('/internal/health',dependencies=[Depends(internal_key)])
def native_health():return {'status':'ready',**identity()}


@app.post('/ask')
def ask(payload:Ask):
    from .evidence import evidence_bundle
    from .place_evidence import add_cited_section, answer_in_place, resolve_place
    from .sources import fallback_providers, wants_literature
    from fastapi import HTTPException
    try:
        place=(resolve_place(payload.question) or (resolve_place(payload.place_reference) if payload.place_reference else None)
               if payload.decoding=='auto' else None)
        bundle=evidence_bundle(payload.question,region_key=payload.region_key,start=payload.start,end=payload.end,
                               source_table=payload.source_table,species_id=payload.species_id,
                               api_source=payload.fallback_source,api_name=payload.fallback_name)
        local_species=bundle.get('species')
        providers=(fallback_providers(payload.question,bundle)
                   if not payload.visual_only and local_species and local_species.get('scientific_name')
                   and (not place or wants_literature(payload.question)) else [])
        if providers and not payload.fallback_source:
            bundle=evidence_bundle(payload.question,region_key=payload.region_key,start=payload.start,end=payload.end,
                                   source_table=payload.source_table,species_id=payload.species_id,
                                   api_source=','.join(providers),api_name=local_species['scientific_name'])
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc
    if bundle['status']=='ambiguous_species':
        candidates=bundle['identity']['matches']
        names=', '.join(dict.fromkeys(r['scientific_name'] for r in candidates if r.get('scientific_name')))
        message=f'Tìm thấy nhiều hồ sơ phù hợp ({names}).' if names else 'Tìm thấy nhiều hồ sơ phù hợp.'
        return {'status':'ambiguous_species','answer':message+' Chọn hồ sơ anh muốn xem.',
                'candidates':candidates,'sources':[]}
    if payload.visual_only:
        found = bool((bundle.get('species') or {}).get('status') == 'found')
        return {**{k:v for k,v in bundle.items() if k not in ('status','documents')},
                'status': 'generated' if found else 'insufficient_evidence',
                'answer': '' if found else 'Chưa xác định được hồ sơ loài để hiển thị.',
                'sources': [], 'answer_origin': 'evidence_policy', 'citation_numbers_valid': True,
                'finish_reason': 'requested_visuals', 'model_inference_executed': False}
    if payload.decoding=='auto':
        from .assistant_context import environmental_context, environmental_intent, measurement_evidence, mentions_gee
        from .context import priority
        from .evidence_reader import reader_reply, requested_fields
        from .grounded_answer import generate_with_evidence, profile_documents
        from .literature import explicit_doi
        from .respond import habitat_sources, literature_answer, source_answer
        from .source_choice import scoped_reply
        scoped=getattr(app.state,'scoped_evidence',False)
        species = bundle.get('species') or {}
        entity = ('species:' + species['id']) if species.get('id') else None
        areas = bundle.get('areas') or []
        if (not payload.map_selection and bundle.get('species') and environmental_intent(payload.question)
                and any(area['table'] == 'nature_reserves' for area in areas)):
            from .reserve_scope import answer_in_reserve
            try:
                reply = answer_in_reserve(payload.question, bundle, payload.start, payload.end)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return {**reply, **{k:v for k,v in bundle.items() if k not in ('status','documents')}}
        if place and not payload.map_selection:
            from .assistant_context import requested_period
            first,last=requested_period(payload.question)
            start=payload.start or (first.isoformat() if first else None)
            end=payload.end or (last.isoformat() if last else None)
            regional=answer_in_place(place,payload.question,bundle,start,end)
            # An explicit place scopes the answer. A previous place is used only for a linked follow-up.
            return {**regional,**{k:v for k,v in bundle.items() if k not in ('status','documents')}}
        if not payload.map_selection and wants_literature(payload.question) and (
            bundle.get('species') or explicit_doi(payload.question)
        ):
            reply=literature_answer(payload.question,bundle['documents'])
            return {**reply,**{k:v for k,v in bundle.items() if k not in ('status','documents')}}
        if not payload.map_selection and re.search(r'\b(?:gbif|inaturalist)\b',payload.question,re.I):
            taxon_docs=[doc for doc in bundle['documents'] if doc.get('group')=='external' and
                        doc.get('source_name') in ('GBIF API','iNaturalist API')]
            if taxon_docs:
                reply=source_answer('Đối chiếu tên khoa học',taxon_docs,app.state.generator.tokenizer)
                return {**reply,**{k:v for k,v in bundle.items() if k not in ('status','documents')}}
        generator = app.state.generator
        reader = getattr(generator, 'evidence_reader', None)
        map_scope=None
        try:
            if payload.map_selection:
                from .map_context import load_map_context
                map_info,map_evidence,regions=load_map_context(payload.map_selection,bundle.get('species'),payload.question)
                map_scope=(map_info,regions)
            context, metrics=environmental_context(payload.question,bundle,payload.start,payload.end,map_scope=map_scope,
                                                   region_key=payload.region_key)
        except ValueError as exc:
            raise HTTPException(status_code=422,detail=str(exc)) from exc
        if context:
            habitat=habitat_sources(bundle) if re.search(
                r'sinh cảnh|sinh trưởng|phát triển|điều kiện sống|môi trường sống',payload.question,re.I
            ) else []
            reply=source_answer('Bối cảnh môi trường',[map_evidence] if map_scope else habitat[:1],
                                app.state.generator.tokenizer,compose=True)
            answer=reply['answer']+'\n\n' if reply['sources'] else ''
            measurements=measurement_evidence(metrics,map_scope[0]['kind'] if map_scope else None,
                                              show_engine=mentions_gee(payload.question))
            for doc in measurements:
                number=len(reply['sources'])+1
                reply['sources'].append({**doc,'number':number})
                answer+=f"{doc['content']} [{number}] "
            if measurements:
                answer=answer.rstrip()+'\n\n'
            reply.update(answer=answer+context['message'],status='generated',finish_reason='environmental_context',
                         environmental_context=context,environmental_metrics=metrics)
            if measurements:
                # Only same-scope values enter the model prompt. Missing measurements remain explicit.
                evidence=measurements+([map_evidence] if map_scope else [])
                required=('environment','occurrence') if map_scope and re.search(r'ghi nhận|bao nhiêu',payload.question,re.I) else ('environment',)
                compose=reader_reply if reader and entity else scoped_reply if scoped else generate_with_evidence
                reply=compose(generator,payload.question,evidence,reply,required_groups=required,
                             required_variables={doc['variable_key'] for doc in measurements},
                             **({'entity_id': entity} if compose is reader_reply else {}))
                if reply['answer_origin'] in ('native_model', 'evidence_reader') or reply['finish_reason']=='scoped_evidence':
                    reply['answer']+='\n\n'+context['message']
                    if habitat:
                        add_cited_section(reply,habitat[:1],heading='Điều kiện sống theo hồ sơ loài')
        elif map_scope:
            reply=source_answer('Điểm hoặc vùng ghi nhận', [map_evidence], app.state.generator.tokenizer, compose=True)
            if re.search(r'sinh cảnh|môi trường|thông tin|bảo tồn|đặc điểm',payload.question,re.I):
                relevant=sorted((doc for doc in bundle['documents'] if doc.get('group') in ('species','conservation')
                                 and doc.get('entity_id')==map_evidence['entity_id']
                                 and priority(payload.question,doc)>0),
                                key=lambda doc: -priority(payload.question,doc))[:2]
                if relevant:
                    details=source_answer('Bằng chứng cấp loài', [map_evidence]+relevant, app.state.generator.tokenizer)
                    paragraphs=details['answer'].split('\n\n',1)
                    if len(paragraphs)==2:
                        details['answer']=paragraphs[0]+'\n\nTheo hồ sơ chung của loài:\n'+paragraphs[1]
                        reply=details
            if reader and entity:
                reply = reader_reply(generator, payload.question, reply['sources'], reply, entity_id=entity,
                                     required_groups=('occurrence',))
            elif scoped:
                reply=scoped_reply(app.state.generator,payload.question,reply['sources'],reply,required_groups=('occurrence',))
            else:
                reply=generate_with_evidence(app.state.generator,payload.question,reply['sources'],reply,
                                             required_groups=('occurrence',))
        else:
            reply=source_answer(payload.question,bundle['documents'],app.state.generator.tokenizer,compose=True)
            overview=bool(re.search(r'thông tin|giới thiệu|chi tiết|tổng quan',payload.question,re.I))
            full=bool(re.search(r'đầy đủ|toàn diện|chi tiết',payload.question,re.I))
            required=('occurrence',) if re.search(r'ghi nhận|xuất hiện|ở đâu',payload.question,re.I) and any(
                doc.get('group')=='occurrence' for doc in bundle['documents']) else ()
            if overview and bundle.get('species'):
                entity='species:'+bundle['species']['id']
                relevant=[doc for doc in bundle['documents'] if doc.get('entity_id')==entity and doc.get('group')=='species']
                documents=profile_documents(payload.question,relevant,app.state.generator.tokenizer)
                if scoped and not reader and getattr(app.state.generator,'source_selector',None):
                    documents=list(profile_variants(documents,app.state.generator.tokenizer))
            else:
                documents=sorted(bundle['documents'],key=lambda doc: -priority(payload.question,doc))
            if full and overview and bundle.get('species'):
                # Keep the additional distribution and conservation sections in a full profile.
                pass
            elif reader and entity and overview:
                reply = reader_reply(generator, payload.question, documents, reply, entity_id=entity,
                                     required_groups=required, required_sources=[doc['document_id'] for doc in documents])
            elif reader and entity and (fields := requested_fields(payload.question)) and not required:
                subjects = [doc for doc in documents if doc.get('entity_id') == entity
                            and (doc.get('source_field') or doc['document_id'].rsplit(':', 1)[-1]) in fields]
                if fields == {'identity'}:
                    subjects = profile_documents(payload.question, subjects, generator.tokenizer)
                fallback = source_answer(payload.question, subjects, generator.tokenizer, compose=True)
                reply = reader_reply(generator, payload.question, subjects, fallback, entity_id=entity)
            elif scoped and overview and bundle.get('species'):
                reply=scoped_reply(app.state.generator,payload.question,documents,reply,required_groups=required)
            elif scoped and required==('occurrence',):
                reply=scoped_reply(app.state.generator,payload.question,
                    [doc for doc in documents if doc.get('group')=='occurrence'][:3],reply,required_groups=required)
            else:
                reply=generate_with_evidence(app.state.generator,payload.question,documents,reply,
                                             required_groups=required,
                                             required_sources=[doc['document_id'] for doc in documents]
                                             if overview and bundle.get('species') else ())
        if map_scope:
            reply['map_context']=map_scope[0]
    elif payload.decoding=='raw':
        reply=app.state.generator.answer(payload.question,bundle['documents'])
        executed=reply.get('status')!='no_evidence'
        reply.update(answer_origin='native_model' if executed else 'evidence_policy',raw_answer=reply.get('answer') if executed else None,model_inference_executed=executed)
        if not executed:
            reply.update(citation_numbers_valid=True,finish_reason='no_evidence')
    else:
        from .respond import source_answer
        reply=source_answer(payload.question,bundle['documents'],app.state.generator.tokenizer)
    return {**reply,
            **{k:v for k,v in bundle.items() if k not in ('status','documents')}}


@app.post('/internal/answer',dependencies=[Depends(internal_key)])
def native_answer(payload:InternalAsk):
    from .respond import requests_statistics,database_statistics
    if any(len(item)>2000 for item in payload.history):raise HTTPException(status_code=422,detail='History item too long')
    lock=app.state.request_lock
    if not lock.acquire(blocking=False):raise HTTPException(status_code=429,detail='Request already running')
    try:
        question,presentation=display_intent(payload.question)
        visual_only = presentation.get('show_text') is False and payload.decoding == 'auto'
        from .assistant_context import requested_month, requested_period
        try:
            asked_start,asked_end=requested_period(question)
            month_only = None if asked_start else requested_month(question)
        except ValueError as exc:
            raise HTTPException(status_code=422,detail=str(exc)) from exc
        entity_id=payload.entity_id
        linked_regions = requests_linked_regions(question)
        selection = None if linked_regions else payload.map_selection
        if linked_regions and payload.map_selection and entity_id:
            from .retrieval import resolve_species
            if resolve_species(question)['status'] != 'not_found':
                entity_id = None
        remembered=payload.conversation_context
        place_reference=None
        period_start,period_end=payload.start,payload.end
        if (remembered and not entity_id and not selection and not payload.region_key and payload.decoding=='auto'
                and (followup_question(question) or visual_only and question == payload.question)):
            from .retrieval import resolve_species
            if resolve_species(question)['status']=='not_found':
                entity_id=remembered.entity_id
                if not linked_regions and not payload.clear_map and not period_start:
                    selection=remembered.map_selection
                if (not linked_regions and not selection and remembered.period and not period_start and not asked_start
                        and not month_only and not requests_latest_period(question)):
                    period_start,period_end=remembered.period.start.isoformat(),remembered.period.end.isoformat()
                if re.search(r'vùng (?:đó|này)|(?:xã|tỉnh) (?:đó|này)|ở đó|tại đó',question,re.I) or (
                        not remembered.entity_id and re.search(r'phổ biến|loài nào|bao nhiêu loài|ghi nhận|môi trường',question,re.I)):
                    place_reference=remembered.place_reference
        if selection and (not entity_id or payload.decoding!='auto' or payload.region_key or period_start or period_end):
            raise HTTPException(status_code=422, detail='Chọn ngữ cảnh bản đồ cùng hồ sơ loài. Nêu kỳ cần xem trong câu hỏi.')
        from .place_evidence import resolve_place
        if not visual_only and not selection and not place_reference and requests_statistics(question) and not resolve_place(question):
            reply=database_statistics()
        else:
            table=None;species=None
            if entity_id:
                parts=entity_id.split(':')
                if len(parts)==3 and parts[0]=='species':table,species=parts[1:]
                elif len(parts)==2:table,species=parts
                else:raise HTTPException(status_code=422,detail='Invalid entity_id')
            # Carry a subject only for an explicit anaphoric follow-up, never an unknown new name.
            if not table and payload.history and re.search(r'\b((?:loài|cây|con) (?:này|đó)|của nó|chúng)\b',question,re.I):
                from .retrieval import resolve_species
                current=resolve_species(question)
                previous=resolve_species(payload.history[-1]) if current['status']=='not_found' else current
                if current['status']=='not_found' and previous['status']=='resolved':
                    table=previous['matches'][0]['table'];species=previous['matches'][0]['species_id']
            reply=ask(Ask(question=question,source_table=table,species_id=species,region_key=payload.region_key,
                          start=period_start,end=period_end,decoding=payload.decoding,include_occurrences=True,
                          map_selection=selection,place_reference=place_reference,visual_only=visual_only))
        if reply['status']=='ambiguous_species':
            candidates=[{'entity_id':'species:'+r['table']+':'+r['species_id'],'names':[r.get('common_name') or r.get('scientific_name') or r['species_id']],
                         'scientific_name':r.get('scientific_name'),'source_table':r['table']} for r in reply['candidates']]
            reply.update(status='insufficient_evidence',answer_origin='evidence_policy',raw_answer=None,
                         model_inference_executed=False,citation_numbers_valid=True,requires_entity_resolution=True,candidates=candidates,finish_reason='ambiguous_entity')
        if reply['status']=='no_evidence':reply['status']='insufficient_evidence'
        sources=[]
        from .source_choice import FIELDS
        for i,d in enumerate(reply.get('sources',[]),1):
            label=FIELDS.get(d.get('source_field'),'').capitalize()
            sources.append({**d,'number':d.get('number',i),'title':d.get('title') or label or d.get('source_name','Nguồn khoa học'),
                            'url':d.get('source_url') or d.get('url'),'source_name':d.get('source_name','PostgreSQL')})
        cited_numbers={int(number) for number in re.findall(r'\[(\d+)\]',reply['answer'])}
        citations=[source for source in sources if source['number'] in cited_numbers]
        occurrences=reply.get('occurrences') or {};records=occurrences.get('records',[]) if isinstance(occurrences,dict) else occurrences
        features=[]
        for record in records:
            lat,lon=record.get('latitude'),record.get('longitude')
            if lat is not None and lon is not None and -90<=float(lat)<=90 and -180<=float(lon)<=180:
                features.append({'type':'Feature','geometry':{'type':'Point','coordinates':[float(lon),float(lat)]},
                                 'properties':{'occurrence_id':record.get('occurrence_id'),'observed_date':str(record.get('observed_date')),'source_url':record.get('source_url')}})
        context=reply.get('species')
        if remembered and remembered.presentation and context and remembered.entity_id=='species:'+context['id']:
            presentation=inherit_display(payload.question,presentation,remembered.presentation)
        profile=None;media=[]
        if payload.decoding=='auto' and context:
            from .assistant_context import species_presentation
            profile,media=species_presentation(context,records,include_media=presentation['show_media'])
            if profile:
                entity='species:'+context['id']
                for source in sources:
                    if source.get('entity_id')==entity or (source.get('group') in {'species','conservation'} and
                            source['document_id'].startswith(context['id']+':')):
                        source['project_url']=profile['url']
        map_records=records if payload.decoding!='auto' and presentation['show_map'] else []
        next_context=None
        if context and context.get('id'):
            next_context={'entity_id':'species:'+context['id']}
            scope=reply.get('map_context',{})
            if selection and presentation['show_map']:
                next_context['map_selection']=selection.model_dump(mode='json',exclude_none=True)
                if scope.get('period_start') and scope.get('period_basis') in ('question','conversation'):
                    next_context['map_selection']['period']={'start':scope['period_start'],'end':scope['period_end']}
                elif month_only or requests_latest_period(question):
                    next_context['map_selection'].pop('period', None)
            else:
                if period_start:
                    next_context['period']={'start':period_start,'end':period_end}
                elif asked_start:
                    next_context['period']={'start':asked_start.isoformat(),'end':asked_end.isoformat()}
        if reply.get('place_context'):
            next_context={**(next_context or {}),'place_reference':reply['place_context']['reference']}
        if next_context:
            next_context['presentation']=presentation
        if presentation['text_only'] or visual_only:
            reply['environmental_metrics']=[]
        if presentation['show_map'] and reply.get('environmental_metrics'):
            from .gee_spatial import environmental_layer
            reply['environmental_map'] = environmental_layer(reply['environmental_metrics'])
        if visual_only and profile and not (presentation['show_map'] or media):
            reply.update(status='insufficient_evidence', answer='Hồ sơ này chưa có ảnh minh họa.')
        return {**reply,**identity(),'sources':sources,'citations':citations,'media':media,'species_profile':profile,
                'occurrences':map_records,'map_geojson':{'type':'FeatureCollection','features':features if map_records else []},
                'occurrence_scope':{'sample_only':True,'not_individual_counts':True,'limit':100},
                'environmental_series':reply.get('environment',[]),'retrieval_profile':'native-linked-sql-keyword-context-v2',
                'request_id':str(uuid.uuid4()),'context':next_context,'presentation':presentation,
                'history_policy':'reuse resolved conversation scope for follow-ups; previous assistant text is not evidence'}
    finally:lock.release()

