"""Revalidate stale explanation links against current speech; preserve editorial decisions."""
import copy
import shutil
from pathlib import Path
from backend.api.sc_api.transcript_review import ReviewStore,digest
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha,object_sha
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings,valid_explanation_binding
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


def prepare(root,item,out,actor):
    store=ReviewStore(Path(root));out=Path(out);out.mkdir(parents=True,exist_ok=True)
    path=out/'refresh-plan.json'
    if path.exists():
        plan=read_json(path)
        if (plan.get('policy'),plan['root'],plan['item'],plan['actor'])!=(POLICY,str(store.root.resolve()),item,actor):
            raise ValueError('Binding refresh directory belongs to another input')
        return plan
    with store.lock(item):
        metadata=authorize(store,item,actor);rows,c=store.load(item)
        pending=stale_events(store,item,rows,c)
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
              'script_sha256':file_sha(store.root/'script_review'/f'{item}.json'),
              'publication_sha256':file_sha(store.root/'script_published'/f'{item}.json')
                   if (store.root/'script_published'/f'{item}.json').exists() else None}
        save_json(out/'script.json',rows);save_json(out/'context.json',c)
        save_json(out/'evidence/slide_evidence.json',{'source_video_sha256':c.get('source_video_sha256'),
            'assets':assets,'occurrences':events})
        plan['evidence_sha256']=file_sha(out/'evidence/slide_evidence.json')
        save_json(path,plan)
    return plan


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
    for b in decisions['bindings']:
        binding=b.get('explanation_binding') or {};proof=binding.get('provenance') or {}
        if not b.get('important') or not binding:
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
        if not answer or any(answer[k]!=b[k] for k in ('category','important','aligned_paragraph_id','helps_reader_understand','cross_channel_notes')):
            raise ValueError('Binding differs from actual model answer')
    with store.lock(item):
        prior=store.receipt(item,operation,actor,request)
        if prior:
            store.version(*store.load(item),prior['version'])
            return prior
        authorize(store,item,actor);rows,c=store.load(item);store.version(rows,c,plan['version'])
        if authorize(store,item,actor)!=plan['metadata_sha256']:raise ValueError('Owner or catalog changed')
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
            if not b.get('important') or not valid_explanation_binding(binding,item,sid,occ,asset,visible,c['paragraph_bindings']):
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
                authorize(store,plan['item'],plan['actor'])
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
            occurrence_timeline=evidence['occurrences'],batch_size=len(plan['event_ids']),
            max_calls=max_calls,budget_usd=budget_usd)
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
