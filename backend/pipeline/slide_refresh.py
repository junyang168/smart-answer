"""Refresh existing Editor slides through the maintained PNG/Markdown pipeline."""
import copy
from pathlib import Path
from backend.api.sc_api.transcript_review import ReviewStore,digest
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha,object_sha
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings,make_explanation_binding,valid_explanation_binding,explanation_members
from backend.pipeline.source_projection import spoken_source_rows
from backend.pipeline.original_slide_extraction import extract_originals,validate_markdown,POLICY
from backend.pipeline.slide_material_source import build_slide_material_package


def authorize(store,item,actor,*,write=True):
    meta,permissions=store.require(actor,item)
    if write and not permissions.intersection({'write_owned_item','write_any_item'}):raise PermissionError('Pipeline actor needs write permission')
    if write and meta.get('assigned_to') and meta['assigned_to']!=actor:raise PermissionError('Item belongs to another actor')
    return digest(meta)


def prepare(root,item,out,actor,*,source_run=None,reuse_materials=None):
    """Freeze existing events and saved important omissions without model calls."""
    store=ReviewStore(Path(root));out=Path(out);out.mkdir(parents=True,exist_ok=True)
    path=out/'refresh-plan.json'
    if path.exists():
        prior=read_json(path)
        if (prior['root'],prior['item'],prior['actor'],prior.get('source_run'),prior.get('reuse_materials'))!=(str(store.root.resolve()),item,actor,str(Path(source_run).resolve()) if source_run else None,str(Path(reuse_materials).resolve()) if reuse_materials else None):raise ValueError('Refresh directory belongs to another input')
        return prior
    with store.lock(item):
        metadata=authorize(store,item,actor,write=False);rows,c=store.load(item)
        explanations=resolve_explanation_bindings(item,rows,c,committed_slide_imports(store,item))
        events={};visible={str(p['index']):p for p in spoken_source_rows(rows)}
        for sid,o in c['occurrences'].items():
            a=c['visual_assets'][o['asset_id']];p=(store.root/a['image']).resolve(strict=True)
            if not p.is_relative_to(store.root.resolve()) or file_sha(p)!=a['image_sha256']:raise ValueError('Editor PNG source drift')
            events[sid]={'event_id':sid,'path':str(p),'image_sha256':a['image_sha256'],
                'time_ms':o.get('time_ms'),'capture_ms':o.get('capture_ms',o.get('time_ms')),
                'kind':'existing_editor_event','explanation_binding':explanations.get(sid),
                'already_current':bool(a.get('source_material') or a.get('manual_resolution'))}
        if source_run:
            run=Path(source_run).resolve(strict=True)
            if read_json(run/'script.json')!=rows:raise ValueError('Saved alignment transcript drift')
            original=read_json(run/'context.json')
            if original['paragraph_bindings']!=c['paragraph_bindings']:raise ValueError('Saved alignment timeline drift')
            if original.get('source_video_sha256')!=c.get('source_video_sha256'):raise ValueError('Saved video identity drift')
            seen=set()
            for part in sorted(run.glob('part-*')):
                ep=part/'evidence/slide_evidence.json';dp=part/'alignment/editor_slide_bindings.json'
                ev=read_json(ep);decisions=read_json(dp)
                if decisions['slide_evidence_sha256']!=file_sha(ep) or decisions['transcript_sha256']!=file_sha(run/'script.json'):
                    raise ValueError('Saved alignment source proof changed')
                assets={a['asset_id']:a for a in ev['assets']};occs={o['event_id']:o for o in ev['occurrences']}
                if ev['source_video_sha256']!=c.get('source_video_sha256'):raise ValueError('Saved evidence video drift')
                for b in decisions['bindings']:
                    sid=b['event_id']
                    if sid in seen:raise ValueError('Duplicate saved alignment event')
                    seen.add(sid)
                    if not b['important']:continue
                    o=occs[sid];a=assets[b['asset_id']];p=(ep.parent/a['original_image']).resolve(strict=True)
                    if o['asset_id']!=b['asset_id'] or file_sha(p)!=a['image_sha256']:raise ValueError('Saved PNG source drift')
                    event={'event_id':sid,'path':str(p),'image_sha256':a['image_sha256'],
                        'time_ms':o['time_ms'],'capture_ms':o.get('capture_ms',o['time_ms']),
                        'kind':o.get('kind','saved_event'),'already_current':False}
                    if sid in events:
                        if any(events[sid][k]!=event[k] for k in ('image_sha256','time_ms','capture_ms')):raise ValueError('Existing event differs from saved alignment')
                        if events[sid]['explanation_binding']:continue
                        event={**events[sid]}
                    pid=b['aligned_paragraph_id']
                    if pid not in visible or not b.get('helps_reader_understand'):raise ValueError('Missing saved explanation')
                    event['explanation_binding']=make_explanation_binding(item,o,a,pid,visible[pid]['text'],c['paragraph_bindings'][pid],b['helps_reader_understand'],{
                        'basis':'saved_model_alignment','alignment_sha256':file_sha(dp),
                        'transcript_sha256':file_sha(run/'script.json'),'context_sha256':file_sha(run/'context.json'),
                        'slide_evidence_sha256':file_sha(ep)})
                    events[sid]=event
            if not seen:raise ValueError('No saved alignment events')
        if not events:raise ValueError('No Editor PNGs; use the video pipeline or provide source_run')
        for event in events.values():
            if not event['already_current'] and not event.get('explanation_binding'):raise ValueError('Missing committed explanation; provide source_run, never infer from placement')
        if any(not e['already_current'] for e in events.values()):authorize(store,item,actor)
        plan={'schema_version':'slide-refresh-plan.v1','item':item,'actor':actor,'root':str(store.root.resolve()),
            'version':digest(store.document_value(rows,c)),'metadata_sha256':metadata,
            'source_video_sha256':c.get('source_video_sha256'),'events':sorted(events.values(),key=lambda e:(e['time_ms'] or 0,e['event_id'])),
            'source_run':str(Path(source_run).resolve()) if source_run else None,
            'reuse_materials':str(Path(reuse_materials).resolve(strict=True)) if reuse_materials else None}
        save_json(out/'refresh-rows.json',rows);save_json(out/'refresh-context.json',c);save_json(path,plan)
    return plan


def verify_materials(evidence,folder):
    """Bind every derived value to the actual saved Sol request, PNG and answer."""
    folder=Path(folder)
    for a in evidence['assets']:
        m=a['source_material'];aid=a['asset_id']
        if m.get('policy')!=POLICY or m['image_sha256']!=a['image_sha256'] or file_sha(folder/a['original_image'])!=a['image_sha256']:
            raise ValueError('Material PNG/policy drift')
        required={'classify','draft','review'} if m['kind']=='text' else {'classify'}
        if m['kind'] not in ('text','diagram','unresolved') or set(m['provenance'])!=required:raise ValueError('Missing independent source review')
        for stage,proof in m['provenance'].items():
            call=folder/'calls'/proof['request_sha256'];request=read_json(call/'request.json');raw=read_json(call/'response.json');state=read_json(call/'state.json')
            if state['status']!='complete' or state['response_sha256']!=file_sha(call/'response.json') or object_sha(raw)!=proof['response_object_sha256'] or object_sha(request)!=proof['request_sha256']:
                raise ValueError('Saved model proof drift or unknown call')
            if request['provider']!='openai' or not all(v=='gpt-6.1-sol' for v in (request['model'],raw['model'],proof['model'])) or raw.get('transport')!='codex_subscription' or proof.get('transport')!='codex_subscription':
                raise ValueError('Sol subscription required')
            if request.get('policy')!=POLICY or request.get('stage')!='slide_original_'+stage:raise ValueError('Saved model stage/policy differs')
            if request['image_sha256s'][request['asset_ids'].index(aid)]!=a['image_sha256']:raise ValueError('Request PNG mismatch')
            value=m['classification'] if stage=='classify' else m['markdown']['draft' if stage=='draft' else 'reviewed']
            if [r for r in raw['answer']['results'] if r['asset_id']==aid]!=[value]:raise ValueError('Material differs from raw response')
            if stage=='review' and [p['draft'] for p in request['payload'] if p['asset_id']==aid]!=[m['markdown']['draft']]:raise ValueError('Review used another draft')
        md=m.get('markdown')
        if md:
            if not md['reviewed']['markdown'].strip():raise ValueError('Empty reviewed Markdown')
            if any(object_sha(md[k])!=md[k+'_sha256'] for k in ('draft','reviewed','verified')):raise ValueError('Markdown hash drift')
            if not m.get('human_review') and md['verified'] is not None and md['verified']!=md['reviewed']['markdown']:raise ValueError('Unrecorded reviewed Markdown modification')
            if md['verified'] is not None:validate_markdown(md['verified'])
        critical=[u for u in m['classification']['uncertainties'] if u['impact']=='content']
        if md:critical += [u for u in md['reviewed']['uncertainties'] if u['impact'] in ('content','unknown')]
        if bool(critical)!=bool(m.get('human_review')):raise ValueError('Critical question cannot be cleared automatically')


def execute(plan,out,*,max_calls,budget_usd,offline=False):
    out=Path(out);root=Path(plan['root']);store=ReviewStore(root);item=plan['item']
    path=out/'slides-receipt.json'
    if path.exists():return verify_delivery(read_json(path))
    pending=[e for e in plan['events'] if not e['already_current']]
    operation='refresh-original-slides-'+object_sha(plan)[:24]
    request={'version':plan['version'],'operation_id':operation,'plan_sha256':object_sha(plan),
        'operations':[{'kind':'attach_visual_slides','id':'g-'+e['event_id']} for e in pending]}
    with store.lock(item):
        if authorize(store,item,plan['actor'],write=bool(pending))!=plan['metadata_sha256']:raise ValueError('Ownership/metadata changed')
        rows,c=store.load(item)
        prior=store.receipt(item,operation,plan['actor'],request) if pending else None
        if prior:
            store.version(rows,c,prior['version'])
            result=delivery_result(root,item,len(pending))
            save_json(path,result);return result
        store.version(rows,c,plan['version'])
        if rows!=read_json(out/'refresh-rows.json') or c!=read_json(out/'refresh-context.json'):raise ValueError('Frozen Editor source changed')
    for event in plan['events']:
        if file_sha(Path(event['path']))!=event['image_sha256']:raise ValueError('Frozen PNG changed')
    source_folder=Path(plan['reuse_materials']) if plan['reuse_materials'] else out/'original-evidence'
    if pending:
        if plan['reuse_materials']:
            evidence=read_json(source_folder/'slide_evidence.json')
        else:
            if offline:raise ValueError('Offline run lacks saved reviewed materials')
            evidence=extract_originals(pending,source_folder,source_video_sha256=plan['source_video_sha256'],max_calls=max_calls,budget_usd=budget_usd)
        verify_materials(evidence,source_folder)
        if evidence['source_video_sha256']!=plan['source_video_sha256']:raise ValueError('Material video mismatch')
        assets={a['image_sha256']:a for a in evidence['assets']}
        for e in pending:
            if e['image_sha256'] not in assets:raise ValueError('Saved material misses an intended PNG')
    with store.lock(item):
        # A commit may have survived a crash before slides-receipt.json was saved.
        prior=store.receipt(item,operation,plan['actor'],request) if pending else None
        rows,c=store.load(item)
        if not prior:
            store.version(rows,c,plan['version'])
            if authorize(store,item,plan['actor'],write=bool(pending))!=plan['metadata_sha256']:raise ValueError('Ownership/metadata changed')
            for event in plan['events']:
                if file_sha(Path(event['path']))!=event['image_sha256']:raise ValueError('PNG changed before commit')
            updated=copy.deepcopy(c);visible={str(p['index']):p for p in spoken_source_rows(rows)}
            for event in pending:
                sid=event['event_id'];a=assets[event['image_sha256']];material=a['source_material']
                current=c['occurrences'].get(sid);aid=current['asset_id'] if current else a['asset_id']
                if current:
                    target=updated['visual_assets'][aid]
                    if target.get('source_material') or target.get('manual_resolution'):raise ValueError('Do not overwrite native material or adjudication')
                    target['source_material']=copy.deepcopy(material);target['source_material_sha256']=object_sha(material)
                else:
                    if aid in updated['visual_assets'] and (updated['visual_assets'][aid]['image_sha256']!=a['image_sha256'] or updated['visual_assets'][aid].get('source_material')!=material):raise ValueError('New event asset identity already occupied')
                    dest=store.folder(item)/'assets'/aid/'original.png'
                    from backend.pipeline.gemini_review import preserve_media
                    preserve_media(source_folder/a['original_image'],dest,a['image_sha256'])
                    updated['visual_assets'].setdefault(aid,{'image':str(dest.relative_to(root)),'image_sha256':a['image_sha256'],
                        'width':a['image_width'],'height':a['image_height'],'source_material':copy.deepcopy(material),
                        'source_material_sha256':object_sha(material)})
                    updated['occurrences'][sid]={'asset_id':aid,'time_ms':event['time_ms'],'capture_ms':event['capture_ms']}
                    binding=explanation_members(event['explanation_binding'])[0]
                    updated['groups'].append({'id':'g-'+sid,'member_ids':[sid],'slide_id':sid,
                        'before_paragraph_id':binding['paragraph_id'],'hidden':False,'reason':binding['reason'],
                        'needs_review':bool(material.get('human_review'))})
                if not valid_explanation_binding(event['explanation_binding'],item,sid,updated['occurrences'][sid],updated['visual_assets'][aid],visible,updated['paragraph_bindings']):raise ValueError('Explanation source drift')
                updated['occurrences'][sid]['explanation_binding']=copy.deepcopy(event['explanation_binding'])
            if pending:store.commit(item,plan['actor'],operation,request,rows,updated,'import_slide_bindings')
        result=delivery_result(root,item,len(pending))
    save_json(path,result);return result


def delivery_result(root,item,updated_events):
        package=build_slide_material_package(root,item)
        return {'schema_version':'slide-refresh-receipt.v1','root':str(root),'item':item,
            'version':package['editor_version'],'events_sha256':package['events_sha256'],
            'event_count':package['stats']['event_count'],'markdowns':sum(e['input_form']=='reviewed_markdown' for e in package['events']),
            'diagrams':sum(e['input_form']=='original_png' for e in package['events']),
            'explanations':package['stats']['explanation_bound_count'],'pending':len(package['pending_events']),
            'explanation_edges':package['stats']['explanation_edge_count'],
            'multi_paragraph_evaluated':package['stats']['multi_paragraph_evaluated_count'],
            'legacy_single_partial':sum(e['explanation_coverage']=='legacy_single_partial' for e in package['events']),
            'coverage_stale':sum(e['explanation_coverage']=='coverage_stale' for e in package['events']),
            'status':'pending_human' if package['pending_events'] else 'complete','updated_events':updated_events}


def verify_delivery(receipt):
    package=build_slide_material_package(Path(receipt['root']),receipt['item'])
    if package['editor_version']!=receipt['version'] or package['events_sha256']!=receipt['events_sha256']:raise ValueError('Delivered Editor source changed')
    if receipt.get('scripture_markdown'):
        from backend.pipeline.scripture_reference_materials import load_materials
        from backend.pipeline.scripture_slide_references import catalog
        store=ReviewStore(Path(receipt['root']));_,context=store.load(receipt['item'])
        source=catalog(store,receipt['item'],context)
        materials=load_materials(store,receipt['item'],source)
        if len(materials)!=receipt['scripture_markdown']['references']:
            raise ValueError('Delivered scripture Markdown scope changed')
    return receipt
