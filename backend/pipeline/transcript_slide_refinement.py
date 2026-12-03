"""Text/PNG refinement with independent Sol review and atomic Editor adoption."""
import copy
import hashlib
from pathlib import Path
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha,object_sha
from backend.pipeline.transcript_correction_contract import packet,validate,postimage,SCHEMA,REVIEW as REVIEW_V1,REVIEW_V2,REVIEW_V3,REVIEW_V4,REVIEW_V5,REVIEW_V6,REVIEW_SCHEMA,review_validate,reviewed_answer
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.pipeline.source_projection import spoken_source_rows,SOFT_DELETION
from backend.api.sc_api.transcript_review import ReviewStore,digest,ReviewError
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings,text_sha,explanation_members,renew_explanation
from backend.pipeline.media_model_calls import saved_call
from backend.pipeline.slide_pilot_models import VisionReviewer

# v6 passed the owner-keyed 24-case eval; historical policies remain verifiable.
POLICY='slide-transcript-refinement.v6'
REVIEW=REVIEW_V6
CANDIDATE_POLICY='slide-transcript-refinement.v6'
POLICIES=Path(__file__).with_name('policies')
PROMPT_PATH=POLICIES/'slide_transcript_refinement_v6.txt'
CANDIDATE_PROMPT_PATH=POLICIES/'slide_transcript_refinement_v6.txt'

def record_policy(record):
    request=record['generation']['request']
    versions={'v1':REVIEW_V1,'v2':REVIEW_V2,'v3':REVIEW_V3,'v4':REVIEW_V4,'v5':REVIEW_V5,'v6':REVIEW_V6}
    policy=record.get('policy') or request.get('policy')
    if policy is None:
        matches=[v for v in versions if request['prompt']==(POLICIES/f'slide_transcript_refinement_{v}.txt').read_text()]
        if len(matches)!=1:raise ValueError('Unknown or ambiguous generation policy')
        policy='slide-transcript-refinement.'+matches[0]
    if not isinstance(policy,str):raise ValueError('Invalid generation policy')
    version=policy.removeprefix('slide-transcript-refinement.')
    if version not in versions:raise ValueError('Unknown generation policy')
    expected=(POLICIES/f'slide_transcript_refinement_{version}.txt').read_text()
    if request['prompt']!=expected:raise ValueError('Generation used different source/policy')
    label=request.get('policy',policy)
    if label!=policy:
        # v6 changes review only: retain the original v5 request and answer bytes.
        if not (version=='v6' and label=='slide-transcript-refinement.v5'
                and expected==(POLICIES/'slide_transcript_refinement_v5.txt').read_text()):
            raise ValueError('Generation policy label mismatch')
    review=record.get('review')
    if review and review['request'].get('policy',policy)!=policy:raise ValueError('Review policy label mismatch')
    return policy,versions[version]


def immutable(path,value):
    if path.exists():
        if read_json(path)!=value:raise ValueError('Frozen refinement artifact changed: '+str(path))
    else:save_json(path,value)

def raw_replacement(raw,visible,edits):
    """Map through soft deletions, never edit hidden or editorial characters."""
    mapping=[];live=[];cursor=0
    for match in SOFT_DELETION.finditer(raw):
        for i in range(cursor,match.start()):live.append(raw[i]);mapping.append(i)
        live.append('\n');mapping.append(None);cursor=match.end()
    for i in range(cursor,len(raw)):live.append(raw[i]);mapping.append(i)
    if ''.join(live)!=visible:raise ValueError('Unsupported visible/raw mapping')
    spans=[]
    for edit in edits:
        selected=mapping[edit['start']:edit['end']]
        if not selected or None in selected or selected!=list(range(selected[0],selected[-1]+1)):
            raise ValueError('Correction crosses deleted/editorial text')
        spans.append({**edit,'start':selected[0],'end':selected[-1]+1})
    result=postimage(raw,spans)
    expected=postimage(visible,edits)
    projected=SOFT_DELETION.sub('\n',result)
    if projected!=expected:raise ValueError('Replacement changes non-target text')
    return result

def prepare(root,item,out,actor,expected_version,*,mode='apply_approved',paragraph_ids=None,reuse=None):
    if mode not in ('candidate_only','apply_approved'):raise ValueError('Unsupported refinement mode')
    store=ReviewStore(Path(root));out=Path(out);out.mkdir(parents=True,exist_ok=True)
    path=out/'refinement-plan.json'
    if path.exists():
        p=read_json(path)
        if (p['root'],p['item'],p['actor'],p['mode'],p['paragraph_ids'],p['reuse'])!=(str(store.root.resolve()),item,actor,mode,paragraph_ids,str(Path(reuse).resolve()) if reuse else None):raise ValueError('Refinement plan input changed')
        return p
    with store.lock(item):
        meta,_=store.require(actor,item,write=True,epoch=store.meta(item)[1].get('assignment_epoch'))
        rows,context=store.load(item);store.version(rows,context,expected_version)
        package=build_slide_material_package(root,item)
        visible=spoken_source_rows(rows);by_id={str(p['index']):p for p in visible}
        holds=(context.get('timing_quality') or {}).get('source_holds') or {}
        grouped={};excluded=[]
        for event in package['events']:
            edges=explanation_members(event.get('explanation_binding'))
            if not edges:excluded.append({'event_id':event['event_id'],'reason':'no_valid_explanation_binding'});continue
            for b in edges:
                pid=b['paragraph_id']
                if pid in holds:excluded.append({'event_id':event['event_id'],'paragraph_id':pid,'reason':'existing_source_hold'});continue
                if paragraph_ids is not None and pid not in paragraph_ids:continue
                asset=context['visual_assets'][event['asset_id']];png=(store.root/asset['image']).resolve()
                if not png.is_relative_to(store.folder(item).resolve()) or file_sha(png)!=event['image_sha256']:raise ValueError('PNG source drift')
                e=copy.deepcopy(event);dest=out/'inputs'/(event['image_sha256']+'.png');dest.parent.mkdir(exist_ok=True)
                if not dest.exists():dest.write_bytes(png.read_bytes())
                if file_sha(dest)!=event['image_sha256']:raise ValueError('Frozen PNG drift')
                # A refinement case gets its exact edge, never the first edge of the page.
                e['explanation_binding']=copy.deepcopy(b)
                e['local_png']=str(dest);grouped.setdefault(pid,[]).append(e)
        cases=[]
        for pid,events in grouped.items():
            n=next(i for i,p in enumerate(visible) if str(p['index'])==pid)
            if len({e['image_sha256'] for e in events})>4:raise ValueError('One paragraph exceeds bounded image capacity')
            cases.append({'id':'p-'+pid,'target_paragraph':by_id[pid],
                'context_paragraphs':[p for p in visible[max(0,n-1):n+2] if str(p['index'])!=pid and str(p['index']) not in holds], 'events':events})
        plan={'schema_version':'transcript-slide-refinement-plan.v1','policy':POLICY,'root':str(store.root.resolve()),
              'item':item,'actor':actor,'epoch':meta['assignment_epoch'],'metadata_sha256':digest(meta),'version':expected_version,
              'rows_sha256':digest(rows),'context_sha256':digest(context),'source_video_sha256':context.get('source_video_sha256'),'events_sha256':package['events_sha256'],
              'groups':copy.deepcopy(context['groups']),'explanation_bindings':resolve_explanation_bindings(item,rows,context,committed_slide_imports(store,item)),
              'mode':mode,'paragraph_ids':paragraph_ids,'reuse':str(Path(reuse).resolve()) if reuse else None,
              'prompt_sha256':file_sha(PROMPT_PATH),'review_prompt_sha256':object_sha(REVIEW),
              'cases':cases,'excluded_events':excluded,'no_eligible_slide_count':len(visible)-len(grouped),'pending_slides':len(package['pending_events'])}
        immutable(out/'source-rows.json',rows);immutable(out/'source-context.json',context);immutable(path,plan)
    return plan

def model_call(out,case,prompt,schema,stage,payload,max_calls,budget_usd,*,policy=None):
    adapter=VisionReviewer('openai',prompt,schema);adapter.config['reasoning']['effort']='medium'
    images=[];ids=[];shas=[]
    for e in case['events']:
        p=Path(e['local_png'])
        if file_sha(p)!=e['image_sha256']:raise ValueError('Frozen PNG changed')
        ids.append(e['event_id']);images.append(p);shas.append(e['image_sha256'])
    request={'stage':'transcript_refinement_'+stage,'policy':policy or POLICY,'case_id':case['id'],'model':adapter.model,
        'provider':'openai','prompt':prompt,'schema':schema,'config':adapter.config,'payload':payload,'image_sha256s':shas}
    content=adapter.contents(ids,images);content[0]['content'].append({'type':'input_text','text':__import__('json').dumps(payload,ensure_ascii=False)})
    raw=saved_call(out/'model',request,.15,lambda:adapter.generate(content),max_calls=max_calls,budget_usd=budget_usd)
    if raw.get('transport')!='codex_subscription' or raw.get('model')!='gpt-6.1-sol' or raw.get('status')!='completed':raise ValueError('Sol subscription required')
    return {'request':request,'raw':raw,'request_sha256':object_sha(request),'response_sha256':object_sha(raw)}

def reuse_generation(reuse,case):
    """Reuse an exact saved current-policy source packet, never its old approval/selection."""
    if not reuse:return None
    root=Path(reuse)
    saved=root/'cases'/(case['id']+'.json')
    if saved.exists():
        record=read_json(saved);verify_case_record(record);proof=record['generation']
        if proof['request']['prompt']==PROMPT_PATH.read_text() and proof['request']['schema']==SCHEMA and proof['request']['payload']==packet(case) and proof['request']['image_sha256s']==[e['image_sha256'] for e in case['events']]:return {**proof,'reused_from':str(saved)}
        return None
    path=root/'answers/v1'/(case['id']+'.json')
    if not path.exists():return None
    answer=read_json(path);folder=root/'model/calls'/answer['request_sha256']
    req=read_json(folder/'request.json');raw=read_json(folder/'response.json');state=read_json(folder/'state.json')
    if req['payload']!=packet(case):return None
    if req['prompt']!=PROMPT_PATH.read_text() or req['schema']!=SCHEMA:return None
    if req['image_sha256s']!=[e['image_sha256'] for e in case['events']]:return None
    if state['status']!='complete' or state['response_sha256']!=file_sha(folder/'response.json'):raise ValueError('Saved generation proof changed')
    if object_sha(req)!=answer['request_sha256'] or object_sha(raw)!=answer['response_sha256'] or raw['answer']!=answer['answer']:raise ValueError('Saved answer mismatch')
    if raw.get('transport')!='codex_subscription' or raw.get('model')!='gpt-6.1-sol':raise ValueError('Saved generation not Sol subscription')
    return {'request':req,'raw':raw,'request_sha256':object_sha(req),'response_sha256':object_sha(raw),'reused_from':str(folder)}

def verify_model_proof(proof):
    req,raw=proof['request'],proof['raw']
    if object_sha(req)!=proof['request_sha256'] or object_sha(raw)!=proof['response_sha256']:raise ValueError('Model proof drift')
    if raw.get('model')!='gpt-6.1-sol' or raw.get('transport')!='codex_subscription' or raw.get('status')!='completed':raise ValueError('Unapproved model transport')

def verify_case_record(record):
    case=record['case'];generation=record['generation'];verify_model_proof(generation)
    policy,review_prompt=record_policy(record)
    if generation['request']['payload']!=packet(case) or generation['request']['schema']!=SCHEMA:raise ValueError('Generation used different source/policy')
    if generation['request']['image_sha256s']!=[e['image_sha256'] for e in case['events']]:raise ValueError('Generation PNG mismatch')
    a=validate(generation['raw']['answer'],case)
    if not a['proposals'] and not a['issues']:
        if record['review'] is not None:raise ValueError('Unexpected review')
        return [],[]
    review=record['review'];verify_model_proof(review)
    if review['request']['image_sha256s']!=[e['image_sha256'] for e in case['events']]:raise ValueError('Review PNG mismatch')
    after=postimage(case['target_paragraph']['text'],a['proposals'])
    payload={**packet(case),'candidate':a,'postimage':after,'postimage_sha256':text_sha(after)}
    if review['request']['payload']!=payload or review['request']['prompt']!=review_prompt or review['request']['schema']!=REVIEW_SCHEMA:raise ValueError('Review used another full postimage')
    review_validate(review['raw']['answer'],a,case['target_paragraph']['text'])
    decision=reviewed_answer(review['raw']['answer'],a)
    verdicts={v['id']:v for v in review['raw']['answer']['edit_verdicts']+review['raw']['answer']['issue_verdicts']}
    questions=[{k:p[k] for k in ('old','occurrence','reason','slide_event_ids')} | {'reason':p['reason']+'；獨立複核：'+verdicts[p['id']]['reason']} for p in a['proposals']+a['issues'] if verdicts[p['id']]['decision']=='needs_human']
    # Paragraph is the dependency group: never assemble an unreviewed subset.
    all_approved=len(decision['proposals'])==len(a['proposals'])
    edits=a['proposals'] if all_approved else []
    return edits,questions

def execute(plan,out,*,max_calls,budget_usd):
    out=Path(out);receipt=out/'refinement-receipt.json'
    if receipt.exists():return verify_delivery(read_json(receipt))
    if plan['prompt_sha256']!=file_sha(PROMPT_PATH) or plan['review_prompt_sha256']!=object_sha(REVIEW):raise ValueError('Frozen refinement policy changed')
    store=ReviewStore(Path(plan['root']));operation='transcript-refinement-'+object_sha(plan)[:28]
    # A crash after atomic commit recovers its proof before any dispatch.
    with store.lock(plan['item']):
        prior=store.receipt(plan['item'],operation,plan['actor'])
        if prior:
            result=delivery(store,plan,prior['version'],operation);immutable(receipt,result);return result
        rows,c=store.load(plan['item']);store.version(rows,c,plan['version'])
        meta,_=store.require(plan['actor'],plan['item'],write=True,epoch=plan['epoch'])
        if digest(meta)!=plan['metadata_sha256']:raise ValueError('Ownership changed')
    records=[]
    from backend.pipeline.media_batch.runtime import progress
    for i,case in enumerate(plan['cases']):
        record_path=out/'cases'/(case['id']+'.json')
        if record_path.exists():record=read_json(record_path)
        else:
            generation=reuse_generation(plan['reuse'],case) or model_call(out,case,PROMPT_PATH.read_text(),SCHEMA,'generate',packet(case),max_calls,budget_usd)
            if generation['request']['image_sha256s']!=[e['image_sha256'] for e in case['events']]:raise ValueError('Generation PNG mismatch')
            a=validate(generation['raw']['answer'],case);review=None
            if a['proposals'] or a['issues']:
                after=postimage(case['target_paragraph']['text'],a['proposals'])
                payload={**packet(case),'candidate':a,'postimage':after,'postimage_sha256':text_sha(after)}
                saved=Path(plan['reuse'])/'cases'/(case['id']+'.json') if plan['reuse'] else None
                prior_record=read_json(saved) if saved and saved.exists() else None
                prior_review=prior_record.get('review') if prior_record else None
                if prior_review and prior_review['request']['payload']==payload and prior_review['request']['prompt']==REVIEW:
                    verify_case_record(prior_record);review={**prior_review,'reused_from':str(saved)}
                else:review=model_call(out,case,REVIEW,REVIEW_SCHEMA,'review',payload,max_calls,budget_usd)
                review_validate(review['raw']['answer'],a,case['target_paragraph']['text'])
            record={'policy':POLICY,'case':case,'generation':generation,'review':review};immutable(record_path,record)
        if record_policy(record)[0]!=POLICY:raise ValueError('Saved case belongs to another policy')
        verify_case_record(record);records.append(record)
        progress('transcript_refinement',i+1,len(plan['cases']),'paragraphs')
    certificate={'schema_version':'transcript-correction-certificate.v1','policy':POLICY,'operation_id':operation,
        'item':plan['item'],'version':plan['version'],'rows_sha256':plan['rows_sha256'],'context_sha256':plan['context_sha256'],
        'epoch':plan['epoch'],'prior_bindings':plan['explanation_bindings'],'records':records,'mode':plan['mode']}
    immutable(out/'correction-certificate.json',certificate)
    if plan['mode']=='candidate_only':
        result={'status':'candidate_only','root':plan['root'],'item':plan['item'],'version':plan['version'],
                'certificate_sha256':object_sha(certificate),'certificate_path':str(out/'correction-certificate.json'),'applied':0,'checked':len(records)}
    else:
        result=apply(store,plan,certificate,operation)
    immutable(receipt,result);return result

def apply(store,plan,certificate,operation):
    if certificate.get('policy')!=plan.get('policy') or any(record_policy(r)[0]!=certificate.get('policy') for r in certificate['records']):
        raise ValueError('Correction certificate and record policy differ')
    item=plan['item'];actor=plan['actor'];request={'operation_id':operation,'version':plan['version'],'certificate_sha256':object_sha(certificate),
        'operations':[{'kind':'apply_transcript_corrections','id':r['case']['target_paragraph']['index']} for r in certificate['records']]}
    changed_ids={str(r['case']['target_paragraph']['index']) for r in certificate['records'] if verify_case_record(r)[0]}
    target_groups={g['id'] for g in plan['groups'] if g.get('before_paragraph_id') in changed_ids or any(b['paragraph_id'] in changed_ids for sid in g['member_ids'] for b in explanation_members(plan['explanation_bindings'].get(sid)))}
    request['operations'] += [{'kind':'preserve_visual_slides','id':gid} for gid in sorted(target_groups)]
    with store.lock(item):
        prior=store.receipt(item,operation,actor,request)
        if prior:return delivery(store,plan,prior['version'],operation)
        rows,c=store.load(item);store.version(rows,c,plan['version'])
        meta,_=store.require(actor,item,write=True,epoch=plan['epoch'])
        if digest(meta)!=plan['metadata_sha256'] or digest(rows)!=certificate['rows_sha256'] or digest(c)!=certificate['context_sha256']:raise ValueError('Refinement source changed')
        updated=copy.deepcopy(c);newrows=copy.deepcopy(rows);by_id={str(p['index']):p for p in newrows}
        visible={str(p['index']):p for p in spoken_source_rows(rows)}
        prior_bindings=resolve_explanation_bindings(item,rows,c,committed_slide_imports(store,item))
        changes=[];issues=copy.deepcopy((c.get('transcript_refinement') or {}).get('issues',[]));prior_issue_count=len(issues);preserved=set()
        for record in certificate['records']:
            edits,questions=verify_case_record(record);case=record['case'];pid=str(case['target_paragraph']['index'])
            if visible[pid]!=case['target_paragraph']:raise ValueError('Target source drift')
            if edits:
                old=by_id[pid]['text'];new=raw_replacement(old,visible[pid]['text'],edits)
                by_id[pid]['text']=new;by_id[pid]['user_id']=actor
                updated['reviews'].pop('p:'+pid,None)
                changes.append({'paragraph_id':pid,'old':old,'new':new,'edits':edits,'old_visible_sha256':text_sha(visible[pid]['text']),
                                'new_visible_sha256':text_sha(postimage(visible[pid]['text'],edits))})
                for sid,b in prior_bindings.items():
                    if not any(e['paragraph_id']==pid for e in explanation_members(b)):continue
                    # Accumulate changes when several paragraphs use the same slide.
                    current=updated['occurrences'][sid].get('explanation_binding',b)
                    newb=renew_explanation(current,{pid:changes[-1]['new_visible_sha256']},lambda old,new: {
                        'basis':'reviewed_transcript_revision','certificate_sha256':object_sha(certificate),
                        'operation_id':operation,'prior_binding_sha256':object_sha(old),'postimage_sha256':new['text_sha256']})
                    updated['occurrences'][sid]['explanation_binding']=newb
                for g in c['groups']:
                    if g.get('before_paragraph_id')==pid or any(e['paragraph_id']==pid for sid in g['member_ids'] for e in explanation_members(prior_bindings.get(sid))):preserved.add(g['id'])
            for q in questions:issues.append({'id':object_sha([operation,pid,q])[:24],'paragraph_id':pid,'old':q['old'],'occurrence':q['occurrence'],'reason':q['reason'],'slide_event_ids':q['slide_event_ids'],'status':'observation' if repeated_filler_observation(visible[pid]['text'],q) else 'needs_human','model_decision':'needs_human','text_sha256':text_sha(postimage(visible[pid]['text'],edits))})
        if not changes and len(issues)==prior_issue_count:
            p=build_slide_material_package(store.root,item)
            return {'schema_version':'transcript-refinement-receipt.v1','root':str(store.root.resolve()),'item':item,'version':plan['version'],
                'operation_id':None,'checked':len(certificate['records']),'applied':0,'issues':sum(q['status']=='needs_human' for q in issues),'status':'pending_human' if any(q['status']=='needs_human' for q in issues) else 'no_changes',
                'explanations':p['stats']['explanation_bound_count'],'events':p['stats']['event_count'],'slide_pending':p['stats']['pending_event_count'],'source_handoff_status':'not_needed'}
        # Explicit, version-bound downstream handoff. It does not claim downstream rebuilds ran.
        if c.get('transcript_refinement'):
            updated.setdefault('transcript_refinement_history',[]).append(copy.deepcopy(c['transcript_refinement']))
        updated['transcript_refinement']={'policy':POLICY,'operation_id':operation,'certificate_sha256':object_sha(certificate),
            'checked':len(certificate['records']),'applied':sum(len(x['edits']) for x in changes),'changed_paragraphs':[x['paragraph_id'] for x in changes],
            'issues':issues,'source_handoff':{'status':'pending_consumers' if changes else 'not_needed','changes':changes},
            'machine_review':True,'human_approval':False}
        for change in changes:
            pid=change['paragraph_id'];binding=updated['paragraph_bindings'][pid]
            for name in ('words','word_timings','word_alignment','character_offsets'):binding.pop(name,None)
            binding['word_alignment_status']='invalidated_by_text_revision'
        if issues:
            timing=updated['timing_quality']=updated.get('timing_quality') or {'status':'qualified'};holds=timing.setdefault('source_holds',{})
            for issue in issues:
                if issue['status']!='needs_human':continue
                pid=issue['paragraph_id']
                if pid not in holds:holds[pid]={'reason':'transcript_content_ambiguity','policy':POLICY,'operation_id':operation,
                    'issue_ids':[q['id'] for q in issues if q['paragraph_id']==pid and q['status']=='needs_human'],
                    'prior_paragraph_state':copy.deepcopy(timing.get('paragraph_states',{}).get(pid))}
                if holds[pid].get('reason')=='transcript_content_ambiguity':timing.setdefault('paragraph_states',{})[pid]={'status':'withheld','reason':'transcript_content_ambiguity'}
        if preserved!=target_groups:raise ValueError('Slide preservation write set drift')
        cert_path=store.folder(item)/'corrections'/(operation+'.json')
        committed=store.commit(item,actor,operation,request,newrows,updated,'apply_transcript_corrections',extra={cert_path:certificate})
        result=delivery(store,plan,committed['version'],operation)
        if result['explanations']!=len(prior_bindings):raise ValueError('Committed explanation bindings were lost')
        return result

def delivery(store,plan,version,operation):
    rows,c=store.load(plan['item']);store.version(rows,c,version)
    p=build_slide_material_package(store.root,plan['item']);value=c.get('transcript_refinement') or {}
    return {'schema_version':'transcript-refinement-receipt.v1','root':str(store.root.resolve()),'item':plan['item'],'version':version,
        'operation_id':operation,'checked':value.get('checked',0),'applied':value.get('applied',0),'issues':len([q for q in value.get('issues',[]) if q['status']=='needs_human']),
        'explanations':p['stats']['explanation_bound_count'],'events':p['stats']['event_count'],'slide_pending':p['stats']['pending_event_count'],
        'source_handoff_status':value.get('source_handoff',{}).get('status'),'status':'pending_human' if any(q['status']=='needs_human' for q in value.get('issues',[])) else 'complete'}

def verify_delivery(receipt):
    store=ReviewStore(Path(receipt['root']));rows,c=store.load(receipt['item']);store.version(rows,c,receipt['version'])
    return receipt

def valid_committed_revision(store,item,revision):
    """Read one committed bounded certificate; never recursively rebuild history."""
    try:
        operation=revision['operation_id'];cert=read_json(store.folder(item)/'corrections'/(operation+'.json'))
        c=revision['context'];value=c['transcript_refinement']
        if cert['item']!=item or cert['operation_id']!=operation or object_sha(cert)!=value['certificate_sha256'] or cert['mode']!='apply_approved':return False
        if revision['before_script_sha256']!=cert['rows_sha256'] or revision['before_context_sha256']!=cert['context_sha256']:return False
        if cert.get('policy')!=value.get('policy') or any(record_policy(r)[0]!=cert.get('policy') for r in cert['records']):return False
        changed={x['paragraph_id']:x for x in value['source_handoff']['changes']}
        visible={str(p['index']):p for p in spoken_source_rows(revision['script'])}
        for record in cert['records']:
            edits,_=verify_case_record(record);pid=str(record['case']['target_paragraph']['index'])
            if not edits:continue
            if pid not in changed or text_sha(visible[pid]['text'])!=changed[pid]['new_visible_sha256']:return False
            if postimage(record['case']['target_paragraph']['text'],edits)!=visible[pid]['text']:return False
        prior=cert.get('prior_bindings') or {e['event_id']:e['explanation_binding'] for r in cert['records'] for e in r['case']['events']}
        for sid,old in prior.items():
            if not any(e['paragraph_id'] in changed for e in explanation_members(old)):continue
            expected=renew_explanation(old,{pid:v['new_visible_sha256'] for pid,v in changed.items()},lambda before,after: {
                'basis':'reviewed_transcript_revision','certificate_sha256':object_sha(cert),'operation_id':operation,
                'prior_binding_sha256':object_sha(before),'postimage_sha256':after['text_sha256']})
            if c['occurrences'][sid].get('explanation_binding')!=expected:return False
        return True
    except (OSError,ValueError,KeyError,TypeError,ReviewError):return False


def resolve_issue(context,rows,issue_id,actor,decision,content_sha256=None):
    if decision not in ('keep_original','confirm_current'):raise ReviewError(400,'請明確判決目前文字')
    issue=next((q for q in (context.get('transcript_refinement') or {}).get('issues',[]) if q['id']==issue_id),None)
    if not issue or issue['status']!='needs_human':raise ReviewError(409,'疑點已處理或版本已變更')
    pid=issue['paragraph_id'];visible={str(p['index']):p for p in spoken_source_rows(rows)}
    row=next((r for r in rows if str(r['index'])==pid),None)
    if pid not in visible or row is None:raise ReviewError(409,'疑點段落已變更，請重新檢查')
    if decision=='keep_original':
        if text_sha(visible[pid]['text'])!=issue['text_sha256']:raise ReviewError(409,'此段已修改，請使用「確認目前文字」判決')
    elif content_sha256!=digest({'text':row['text'],**context['paragraph_bindings'].get(pid,{})}):
        raise ReviewError(412,'待判決段落已更新，請重新檢查目前文字')
    issue.update(status='resolved',decision=decision,actor=actor,resolved_text_sha256=text_sha(visible[pid]['text']))
    holds=(context.get('timing_quality') or {}).get('source_holds') or {}
    hold=holds.get(pid,{})
    if hold.get('reason')=='transcript_content_ambiguity' and not any(q['paragraph_id']==pid and q['status']=='needs_human' for q in context['transcript_refinement']['issues']):
        holds.pop(pid,None)
        states=context['timing_quality'].setdefault('paragraph_states',{})
        if hold.get('prior_paragraph_state') is not None:states[pid]=hold['prior_paragraph_state']
        else:states.pop(pid,None)


def repeated_filler_observation(text,question):
    """Retain a surface token between repeated clauses without asserting its spelling."""
    import re
    from backend.pipeline.transcript_correction_contract import locate
    old=question['old'];reason=question['reason']
    if len(old)!=1 or old in '不未非無没沒有只才必勿否是能可要得錯对對':return False
    if not any(term in reason for term in ('口語重複','口語中斷','中斷起語')):return False
    start,end=locate(text,old,question['occurrence'])
    if start==0 or end==len(text) or text[start-1] not in '，,；;。' or text[end] not in '，,；;。':return False
    left=[s.strip() for s in re.split(r'[，,。；;！？!?\n]',text[:start]) if s.strip()]
    right=text[end:].lstrip('，,。；;！？!? \n')
    return bool(left and len(left[-1])>=4 and right.startswith(left[-1]))
