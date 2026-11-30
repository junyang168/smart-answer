"""Revalidate stale explanation links against current speech; preserve editorial decisions."""
import copy
import shutil
from pathlib import Path
from backend.api.sc_api.transcript_review import ReviewStore,digest
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha,object_sha
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings,valid_explanation_binding,explanation_members,explanation_coverage,transcript_projection_sha
from backend.pipeline.source_projection import spoken_source_rows
from backend.pipeline.slide_refresh import authorize,delivery_result,verify_delivery
from backend.pipeline.slide_editor_alignment import align_and_filter_important_slides

POLICY='current-transcript-slide-binding-refresh.v1'


def verify_evidence(plan,out):
    out=Path(out)
    if file_sha(out/'evidence/slide_evidence.json')!=plan['evidence_sha256']:
        raise ValueError('Frozen evidence changed')
    for a in read_json(out/'evidence/slide_evidence.json')['assets']:
        path=Path(a['original_image']).resolve(strict=True)
        if not path.is_relative_to(out.resolve()) or file_sha(path)!=a['image_sha256']:
            raise ValueError('Frozen PNG changed')


def stale_events(store,item,rows,context):
    valid=resolve_explanation_bindings(item,rows,context,committed_slide_imports(store,item))
    visible={sid for g in context['groups'] if not g.get('hidden') for sid in g['member_ids']}
    return sorted(visible-set(valid))


def authorize_binding_maintenance(store,item,actor,authority=None):
    if authority is None:return authorize(store,item,actor)
    # Local, explicitly scoped maintenance. Never claim another editor's identity
    # or mutate assignments; ordinary interactive edits retain their own gates.
    metadata,permissions=store.require(actor,item)
    rows,context=store.load(item)
    scope=next((j for j in authority.get('scope',[]) if j.get('item')==item),None)
    if (authority.get('schema_version')!='slide-binding-maintenance-authority.v1'
            or authority.get('actor')!=actor or authority.get('operation')!='explanation_bindings_only'
            or not authority.get('owner_directive') or not authority.get('ticket')
            or 'read_any_item' not in permissions or not permissions.intersection({'assign_item','assign_any_item'}) or not scope
            or scope.get('version')!=digest(store.document_value(rows,context))):
        raise PermissionError('Missing exact owner-authorized binding-maintenance scope')
    return digest(metadata)


def alignment_timeline(store,item,context,events):
    """Include committed scripture-only switches even when not importing those pages."""
    from backend.pipeline.scripture_slide_references import catalog
    source=catalog(store,item,context)
    by_id={e['event_id']:copy.deepcopy(e) for e in events}
    for ref in source['references']:
        sid=ref['event_id']
        if sid in by_id:
            if (by_id[sid]['time_ms'],by_id[sid].get('capture_ms',by_id[sid]['time_ms']))!=(ref['time_ms'],ref['capture_ms']):
                raise ValueError('Scripture occurrence conflicts with main timeline')
        else:
            by_id[sid]={k:ref[k] for k in ('event_id','time_ms','capture_ms','image_sha256')}
            by_id[sid]['kind']='scripture_reference_only'
    return sorted(by_id.values(),key=lambda e:(e['time_ms'],e['event_id']))


def prepare_timeline_recovery(plan,out,event_ids):
    """Freeze the omitted source, preserving original plan, requests and answers."""
    out=Path(out);store=ReviewStore(Path(plan['root']))
    path=out/'alignment-input-recovery.json'
    if path.exists():raise ValueError('Timeline recovery already reserved')
    with store.lock(plan['item']):
        authorize_binding_maintenance(store,plan['item'],plan['actor'],plan.get('maintenance_authority'))
        rows,c=store.load(plan['item']);store.version(rows,c,plan['version'])
        original=read_json(out/'alignment/editor_slide_bindings.json')
        selected=[b for b in original['bindings'] if b['event_id'] in event_ids]
        if (not event_ids or len(set(event_ids))!=len(event_ids) or len(selected)!=len(event_ids)
                or any(not b.get('alignment_uncertainties') for b in selected)):
            raise ValueError('Recovery requires exact saved unresolved events')
        evidence=read_json(out/'evidence/slide_evidence.json')
        timeline=alignment_timeline(store,plan['item'],c,evidence['occurrences'])
        if timeline==evidence['occurrences']:raise ValueError('No omitted timeline source')
        archive=out/'alignment/editor_slide_bindings.before-input-recovery.json'
        if archive.exists():raise ValueError('Original alignment archive already exists')
        save_json(archive,original)
        value={'schema_version':'slide-alignment-input-recovery.v1','plan_sha256':object_sha(plan),
               'original_alignment_sha256':file_sha(archive),'event_ids':event_ids,'timeline':timeline}
        save_json(path,value)
        return value


def recover_timeline(plan,out,decisions,*,max_calls,budget_usd):
    out=Path(out);path=out/'alignment-input-recovery.json'
    if not path.exists():return decisions
    recovery=read_json(path);store=ReviewStore(Path(plan['root']))
    original=out/'alignment/editor_slide_bindings.before-input-recovery.json'
    if (recovery.get('schema_version')!='slide-alignment-input-recovery.v1'
            or recovery['plan_sha256']!=object_sha(plan) or file_sha(original)!=recovery['original_alignment_sha256']
            or recovery['timeline']!=alignment_timeline(store,plan['item'],read_json(out/'context.json'),
                read_json(out/'evidence/slide_evidence.json')['occurrences'])):
        raise ValueError('Timeline recovery source drift')
    # Dispatch is possible only in the original task with its durable shared reservation.
    from backend.pipeline.media_batch.engineering_recovery import receipts,verify
    from backend.pipeline.media_batch.gemini_plan import implementation
    import os,json
    ctx=json.loads(os.getenv('MEDIA_BATCH_CONTEXT','{}'))
    payload=read_json(Path(ctx['payload_path']))
    verify(payload,implementation())
    receipt=read_json(receipts(out)[-1])
    if receipt['failed_task']!=ctx.get('task') or receipt['proof'].get(path.name)!=file_sha(path):
        raise ValueError('Timeline recovery lacks the original bounded reservation')
    repaired=align_and_filter_important_slides(out/'evidence',out/'script.json',out/'alignment',
        context_path=out/'context.json',provider='openai',event_ids=recovery['event_ids'],
        occurrence_timeline=recovery['timeline'],batch_size=6,max_calls=max_calls,budget_usd=budget_usd,multi_paragraph=True)
    replacements={b['event_id']:b for b in repaired['bindings']}
    merged={**decisions,'bindings':[replacements.get(b['event_id'],b) for b in decisions['bindings']]}
    save_json(out/'alignment/editor_slide_bindings.json',merged)
    return merged


def prepare(root,item,out,actor,*,event_ids=None,multi_paragraph=False,alignment_batch_size=None,maintenance_authority=None):
    store=ReviewStore(Path(root));out=Path(out);out.mkdir(parents=True,exist_ok=True)
    authority=read_json(Path(maintenance_authority)) if isinstance(maintenance_authority,(str,Path)) else maintenance_authority
    path=out/'refresh-plan.json'
    if path.exists():
        plan=read_json(path)
        if (plan.get('policy'),plan['root'],plan['item'],plan['actor'])!=(POLICY,str(store.root.resolve()),item,actor):
            raise ValueError('Binding refresh directory belongs to another input')
        if (plan.get('multi_paragraph',False),plan.get('requested_event_ids'))!=(multi_paragraph,event_ids):
            raise ValueError('Refresh mode or selected event scope changed')
        if plan.get('maintenance_authority')!=authority:raise ValueError('Maintenance authority changed')
        if alignment_batch_size is not None and plan.get('alignment_batch_size')!=alignment_batch_size:raise ValueError('Alignment batch size changed')
        return plan
    with store.lock(item):
        metadata=authorize_binding_maintenance(store,item,actor,authority);rows,c=store.load(item)
        pending=stale_events(store,item,rows,c)
        if event_ids is not None:
            visible={sid for g in c['groups'] if not g.get('hidden') for sid in g['member_ids']}
            if not event_ids or len(event_ids)!=len(set(event_ids)) or not set(event_ids)<=visible:
                raise ValueError('Refresh scope includes unknown, duplicate or hidden events')
            pending=list(event_ids)
        elif multi_paragraph:
            raise ValueError('Experimental multi-paragraph mode requires an explicit event scope')
        if authority is not None:
            scope=next(j for j in authority['scope'] if j['item']==item)
            if set(pending)!=set(scope['event_ids']):raise ValueError('Maintenance event scope changed')
        size=alignment_batch_size if alignment_batch_size is not None else min(6,len(pending)) if multi_paragraph else len(pending)
        if pending and (not isinstance(size,int) or isinstance(size,bool) or size<1 or (multi_paragraph and size>6)):
            raise ValueError('Multi-paragraph batches must contain 1 to 6 images')
        assets=[]
        for aid,a in c['visual_assets'].items():
            source=(store.root/a['image']).resolve(strict=True)
            if not source.is_relative_to(store.root.resolve()) or file_sha(source)!=a['image_sha256']:
                raise ValueError('Existing slide PNG changed')
            target=out/'evidence/assets'/aid/'original.png';target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists() and file_sha(target)!=a['image_sha256']:raise ValueError('Frozen PNG changed')
            if not target.exists():shutil.copyfile(source,target)
            assets.append({**a,'asset_id':aid,'original_image':str(target.resolve()),'svg':None})
        events=[{'event_id':sid,**o,'capture_ms':o.get('capture_ms',o['time_ms']),'kind':'existing_editor_event'}
                for sid,o in c['occurrences'].items()]
        events.sort(key=lambda o:(o['time_ms'],o['event_id']))
        plan={'policy':POLICY,'root':str(store.root.resolve()),'item':item,'actor':actor,
              'version':digest(store.document_value(rows,c)),'metadata_sha256':metadata,
              'source_video_sha256':c.get('source_video_sha256'),'event_ids':pending,
              'multi_paragraph':multi_paragraph,'requested_event_ids':event_ids,
              'alignment_batch_size':size,'maintenance_authority':authority,
              'alignment_timeline':alignment_timeline(store,item,c,events),
              'script_sha256':file_sha(store.root/'script_review'/f'{item}.json'),
              'publication_sha256':file_sha(store.root/'script_published'/f'{item}.json')
                   if (store.root/'script_published'/f'{item}.json').exists() else None}
        save_json(out/'script.json',rows);save_json(out/'context.json',c)
        save_json(out/'evidence/slide_evidence.json',{'source_video_sha256':c.get('source_video_sha256'),
            'assets':assets,'occurrences':events})
        plan['evidence_sha256']=file_sha(out/'evidence/slide_evidence.json')
        save_json(path,plan)
    return plan


def validate_evaluation_keys(plan,out,decisions):
    authority=plan.get('maintenance_authority') or {}
    scope=next((j for j in authority.get('scope',[]) if j.get('item')==plan['item']),{})
    results=[]
    by_id={b['event_id']:b for b in decisions['bindings']}
    for key in scope.get('evaluation_keys',[]):
        if not key.get('owner_approved') or key['source_projection_sha256']!=transcript_projection_sha(read_json(Path(out)/'script.json')):
            raise ValueError('Owner evaluation key does not bind this source')
        b=by_id[key['event_id']]
        actual={e['paragraph_id'] for e in explanation_members(b.get('explanation_binding'))}
        expected=set(key['paragraph_ids'])
        missing=sorted(expected-actual)
        extra=sorted(actual-expected) if key['match']=='exact' else []
        edges=explanation_members(b.get('explanation_binding'))
        if edges and any(e['image_sha256']!=key['image_sha256'] for e in edges):raise ValueError('Evaluation PNG differs')
        results.append({'event_id':key['event_id'],'covered':len(expected&actual),'missing':missing,'extra':extra})
    save_json(Path(out)/'owner-key-evaluation.json',results)
    if any(r['missing'] or r['extra'] for r in results):
        raise ValueError('Alignment regressed against the owner-approved key; original answers retained')
    return results


def apply(plan,out,decisions):
    """Commit only newly proven links. A confirmed picture is never a semantic proof."""
    out=Path(out);store=ReviewStore(Path(plan['root']));item=plan['item'];actor=plan['actor']
    request={'version':plan['version'],'plan_sha256':object_sha(plan),
             'alignment_sha256':file_sha(out/'alignment/editor_slide_bindings.json'),
             'operations':[{'kind':'preserve_slide_explanations','id':g['id']}
                for g in read_json(out/'context.json')['groups'] if set(g['member_ids'])&set(plan['event_ids'])]}
    operation='refresh-slide-bindings-'+object_sha(request)[:24]
    if decisions!=read_json(out/'alignment/editor_slide_bindings.json'):
        raise ValueError('Alignment decision changed after saving')
    verify_evidence(plan,out)
    validate_evaluation_keys(plan,out,decisions)
    for b in decisions['bindings']:
        binding=b.get('explanation_binding') or {};members=explanation_members(binding)
        proof=members[0].get('provenance',{}) if members else {}
        if (not plan.get('multi_paragraph') and not b.get('important')) or not binding or b.get('alignment_uncertainties'):
            raise ValueError('Explanation remains unresolved; never inferred from a picture confirmation')
        folder=out/'alignment/calls'/proof.get('request_sha256','missing')
        raw=read_json(folder/'response.json');req=read_json(folder/'request.json');state=read_json(folder/'state.json')
        if (state.get('status')!='complete' or state.get('response_sha256')!=file_sha(folder/'response.json')
                or object_sha(req)!=proof.get('request_sha256') or object_sha(raw)!=proof.get('response_sha256')
                or req.get('transcript_sha256')!=file_sha(out/'script.json')
                or req.get('context_sha256')!=file_sha(out/'context.json')
                or req.get('slide_evidence_sha256')!=plan['evidence_sha256']
                or raw.get('model')!='gpt-6.1-sol' or raw.get('transport')!='codex_subscription'):
            raise ValueError('Saved alignment proof is missing, stale or not Sol subscription')
        answer=next((r for r in raw['answer']['results'] if r['event_id']==b['event_id']),None)
        fields=('category','important','helps_reader_understand','cross_channel_notes')
        fields+=('explained_paragraphs','alignment_uncertainties') if 'explained_paragraphs' in b else ('aligned_paragraph_id',)
        if 'explained_paragraphs' in b:
            if explanation_coverage(binding,read_json(out/'script.json'))!='multi_paragraph_evaluated':
                raise ValueError('Multi-paragraph coverage source drift')
            if ([{'paragraph_id':e['paragraph_id'],'reason':e['reason']} for e in members]!=b['explained_paragraphs']
                    or any(e['provenance']!=proof for e in members)):
                raise ValueError('Explanation edges differ from actual model answer')
        if not answer or any(answer[k]!=b[k] for k in fields):
            raise ValueError('Binding differs from actual model answer')
    with store.lock(item):
        prior=store.receipt(item,operation,actor,request)
        if prior:
            store.version(*store.load(item),prior['version'])
            return prior
        authorize_binding_maintenance(store,item,actor,plan.get('maintenance_authority'));rows,c=store.load(item);store.version(rows,c,plan['version'])
        if authorize_binding_maintenance(store,item,actor,plan.get('maintenance_authority'))!=plan['metadata_sha256']:raise ValueError('Owner or catalog changed')
        if rows!=read_json(out/'script.json') or c!=read_json(out/'context.json'):raise ValueError('Frozen source changed')
        publication=store.root/'script_published'/f'{item}.json'
        if plan['publication_sha256'] is not None and file_sha(publication)!=plan['publication_sha256']:
            raise ValueError('Published source changed')
        selected={b['event_id']:b for b in decisions['bindings']}
        if len(selected)!=len(decisions['bindings']) or set(selected)!=set(plan['event_ids']):
            raise ValueError('Explanation refresh scope changed')
        visible={str(p['index']):p for p in spoken_source_rows(rows)};updated=copy.deepcopy(c)
        for sid,b in selected.items():
            occ=c['occurrences'][sid];asset=c['visual_assets'][occ['asset_id']]
            if file_sha(store.root/asset['image'])!=asset['image_sha256']:raise ValueError('Live PNG changed')
            binding=b.get('explanation_binding')
            if ((not plan.get('multi_paragraph') and not b.get('important'))
                    or not valid_explanation_binding(binding,item,sid,occ,asset,visible,c['paragraph_bindings'])):
                raise ValueError('Explanation remains unresolved; retained for source adjudication, never inferred from placement')
            updated['occurrences'][sid]['explanation_binding']=copy.deepcopy(binding)
        assert updated['groups']==c['groups'] and updated['reviews']==c['reviews']
        return store.commit(item,actor,operation,request,rows,updated,'import_slide_bindings')


def execute(plan,out,*,max_calls,budget_usd,offline=False):
    out=Path(out);receipt=out/'slides-receipt.json'
    if receipt.exists():return verify_delivery(read_json(receipt))
    if plan['event_ids']:
        saved=out/'alignment/editor_slide_bindings.json'
        store=ReviewStore(Path(plan['root']))
        if not saved.exists():
            with store.lock(plan['item']):
                authorize_binding_maintenance(store,plan['item'],plan['actor'],plan.get('maintenance_authority'))
                live_rows,live=store.load(plan['item']);store.version(live_rows,live,plan['version'])
                for sid in plan['event_ids']:
                    asset=live['visual_assets'][live['occurrences'][sid]['asset_id']]
                    if file_sha(store.root/asset['image'])!=asset['image_sha256']:
                        raise ValueError('Live PNG changed')
        if offline and not saved.exists():raise ValueError('Offline refresh lacks alignment proof')
        evidence=read_json(out/'evidence/slide_evidence.json')
        verify_evidence(plan,out)
        decisions=read_json(saved) if offline else align_and_filter_important_slides(out/'evidence',out/'script.json',out/'alignment',
            context_path=out/'context.json',provider='openai',event_ids=plan['event_ids'],
            occurrence_timeline=plan.get('alignment_timeline',evidence['occurrences']),batch_size=plan.get('alignment_batch_size',len(plan['event_ids'])),
            max_calls=max_calls,budget_usd=budget_usd, multi_paragraph=plan.get('multi_paragraph',False))
        if not offline:decisions=recover_timeline(plan,out,decisions,max_calls=max_calls,budget_usd=budget_usd)
        apply(plan,out,decisions)
    result=delivery_result(Path(plan['root']),plan['item'],len(plan['event_ids']))
    store=ReviewStore(Path(plan['root']));rows,c=store.load(plan['item'])
    if stale_events(store,plan['item'],rows,c):raise ValueError('Saved explanation refresh is incomplete')
    if file_sha(store.root/'script_review'/f"{plan['item']}.json")!=plan['script_sha256']:
        raise ValueError('Spoken manuscript changed during binding refresh')
    publication=store.root/'script_published'/f"{plan['item']}.json"
    if plan['publication_sha256'] is not None and file_sha(publication)!=plan['publication_sha256']:
        raise ValueError('Published manuscript changed during binding refresh')
    save_json(receipt,result);return result


def verify_experiment_source(plan,out):
    out=Path(out);store=ReviewStore(Path(plan['root']))
    with store.lock(plan['item']):
        rows,c=store.load(plan['item']);store.version(rows,c,plan['version'])
        if authorize(store,plan['item'],plan['actor'])!=plan['metadata_sha256']:
            raise ValueError('Experiment ownership drift')
        if rows!=read_json(out/'script.json') or c!=read_json(out/'context.json'):
            raise ValueError('Frozen experiment source drift')
        if file_sha(store.root/'script_review'/f"{plan['item']}.json")!=plan['script_sha256']:
            raise ValueError('Experiment source drift')
        for sid in plan['event_ids']:
            a=c['visual_assets'][c['occurrences'][sid]['asset_id']]
            if file_sha(store.root/a['image'])!=a['image_sha256']:raise ValueError('Experiment live PNG drift')
        publication=store.root/'script_published'/f"{plan['item']}.json"
        if plan['publication_sha256'] is not None and file_sha(publication)!=plan['publication_sha256']:
            raise ValueError('Published source drift')


def experiment(plan,out,*,max_calls=1):
    """One bounded saved model run; never import or modify a manuscript."""
    if not plan.get('multi_paragraph'):
        raise ValueError('Experiment requires explicit multi-paragraph mode')
    out=Path(out);verify_evidence(plan,out);verify_experiment_source(plan,out)
    evidence=read_json(out/'evidence/slide_evidence.json')
    result=align_and_filter_important_slides(out/'evidence',out/'script.json',out/'alignment',
        context_path=out/'context.json',provider='openai',event_ids=plan['event_ids'],
        occurrence_timeline=evidence['occurrences'],batch_size=len(plan['event_ids']),
        max_calls=max_calls,budget_usd=1,multi_paragraph=True)
    verify_experiment_source(plan,out)
    report={'schema_version':'slide-multiple-paragraph-experiment.v1','item':plan['item'],
        'source_version':plan['version'],'production_write':False,
        'event_count':len(result['bindings']),
        'edge_count':sum(len(explanation_members(b.get('explanation_binding'))) for b in result['bindings']),
        'bindings':result['bindings']}
    save_json(out/'experiment-report.json',report)
    return report


def main():
    import argparse,json
    parser=argparse.ArgumentParser(description='Read-only multi-paragraph slide experiment')
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--item',required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--actor',required=True)
    parser.add_argument('--event-id',action='append',required=True)
    args=parser.parse_args()
    plan=prepare(args.root,args.item,args.out,args.actor,event_ids=args.event_id,multi_paragraph=True)
    result=experiment(plan,args.out)
    print(json.dumps({k:v for k,v in result.items() if k!='bindings'},ensure_ascii=False))


if __name__=='__main__':main()
