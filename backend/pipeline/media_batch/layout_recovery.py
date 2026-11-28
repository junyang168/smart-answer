"""Bounded, model-free display repair for saved, fidelity-passing slide holds."""
import copy,json
from pathlib import Path
from psycopg.types.json import Jsonb
from .runtime import file_sha,lock_held,atomic,ensure_storage
from .store import key,Conflict
from .engineering_recovery import verify,receipts
from .gemini_plan import implementation


def effective_holds(result):
    original=result.get('held',[]);r=result.get('display_recovery') or {}
    if (r.get('schema_version')!='media-layout-display-recovery.v1'
            or r.get('original_report_sha256')!=result.get('report_sha256')):return original
    added=r.get('added_event_ids',[]);remaining=r.get('remaining_held',[])
    old={e['event_id']:e for e in original}
    if (len(set(added))!=len(added) or any(i not in old or not old[i]['reason'].startswith('layout:') for i in added)
            or remaining!=[e for e in original if e['event_id'] not in added]):return original
    return remaining


def apply(store,batch,task_id):
    from backend.pipeline.editor_slide_runner import collect,display_assets,assemble
    from backend.pipeline.slide_editor_alignment import import_bindings_to_review
    from backend.api.sc_api.transcript_review import ReviewStore,digest
    from backend.pipeline.slide_change_pilot import read_json,save_json
    with store.connection() as c:
        h=c.execute('SELECT * FROM media_ingest.batches WHERE id=%s',(batch,)).fetchone()
        t=c.execute('SELECT * FROM media_ingest.tasks WHERE id=%s',(task_id,)).fetchone()
        slide=c.execute("SELECT s.* FROM media_ingest.tasks s JOIN media_ingest.batch_tasks b ON b.task=s.id WHERE b.batch=%s AND s.recording=%s AND s.stage='slides'",(batch,t['recording'])).fetchone()
    if h['desired']!='paused' or t['stage']!='delivery' or t['state']!='failed' or slide['state']!='complete':
        raise Conflict('Pause the original partial delivery before display recovery')
    payload=t['payload'];out=Path(payload['out']);run=out/'editor-slides'
    if lock_held(out/'leases'/task_id):raise Conflict('Delivery worker is live')
    ensure_storage(h['config']);verify(payload,implementation())
    bound=read_json(receipts(out)[-1])
    if bound['failed_task']!=task_id or bound['batch']!=batch:raise Conflict('Recovery reservation belongs to another task')
    source=Path(payload['info']['source']);snap=read_json(run/'snapshot.json')
    original=slide['result'];report=run/'report.json'
    if file_sha(source)!=snap['source'] or file_sha(report)!=original['report_sha256']:
        raise Conflict('Saved display source/report changed')
    target=out/'layout-display-recovery';target.mkdir(exist_ok=True)
    proof_path=target/'receipt.json';intent_path=target/'intent.json'
    review=ReviewStore(Path(payload['config']['review_root']));folder=review.folder(payload['item'])
    if proof_path.exists():
        proof=read_json(proof_path)
        if proof['batch']!=batch or proof['task']!=task_id or proof['original_report_sha256']!=original['report_sha256']:
            raise Conflict('Saved display recovery changed')
        _check_import(review,payload['item'],target,proof)
        return _record(store,batch,slide['id'],proof,proof_path,original,h['calls'])
    if intent_path.exists():
        intent=read_json(intent_path)
    else:
        held=[e for e in original['held'] if e['reason'].startswith('layout:')]
        if not held:raise Conflict('No saved layout-only holds')
        _,bindings,assets=collect(run,snap)
        selected=[copy.deepcopy(bindings[e['event_id']]) for e in held]
        chosen={b['asset_id']:assets[b['asset_id']] for b in selected}
        if any(a['fidelity_review']['status']!='passed' for a in chosen.values()):
            raise Conflict('Fidelity rejection cannot become a display repair')
        checks=display_assets(chosen,target)
        if any(a.get('display_note')!='source-glyphs.v1' or not checks.get(aid)
               or checks[aid]['outside'] or checks[aid]['overlaps'] for aid,a in chosen.items()):
            raise Conflict('Source-glyph display repair did not verify')
        with review.lock(payload['item']):
            rows,ctx=review.load(payload['item']);version=digest(review.document_value(rows,ctx))
            prior_id='import-slides-'+file_sha(run/'editor_slide_bindings.json')[:16]+'-'+file_sha(run/'slide_evidence.json')[:16]
            prior=read_json(folder/'operations'/f'{prior_id}.json')
            if prior['state']!='committed' or prior['result']['version']!=version:
                raise Conflict('Editor changed after the original slide import')
            if rows!=read_json(run/'script.json') or ctx['paragraph_bindings']!=read_json(run/'context.json')['paragraph_bindings']:
                raise Conflict('Saved alignment no longer matches Editor text/timing')
        # Replay the complete selection policy, not just the five held files.
        import shutil
        post=target/'full-postimage';post.mkdir(exist_ok=True)
        for name in ('script.json','context.json'):shutil.copyfile(run/name,post/name)
        assemble(run,snap,post)
        old_ids={b['event_id'] for b in read_json(run/'editor_slide_bindings.json')['bindings']}
        new_ids={b['event_id'] for b in read_json(post/'editor_slide_bindings.json')['bindings']}
        if old_ids-new_ids or new_ids-old_ids!={e['event_id'] for e in held}:
            raise Conflict('Display repair changes selection beyond saved layout holds')
        save_json(target/'before.json',{'rows':rows,'context':ctx})
        save_json(target/'slide_evidence.json',{'source_video_sha256':snap['source'],'assets':list(chosen.values()),
            'occurrences':[{'event_id':b['event_id'],'asset_id':b['asset_id'],'time_ms':b['time_ms'],'capture_ms':b['capture_ms'],'kind':'layout_display_recovery'} for b in selected]})
        save_json(target/'editor_slide_bindings.json',{'bindings':selected})
        intent={'batch':batch,'task':task_id,'original_report_sha256':original['report_sha256'],
            'expected_version':version,'added_event_ids':[e['event_id'] for e in held],
            'operation_id':'layout-display-'+key([batch,task_id,original['report_sha256']])[:40],
            'postimage_report_sha256':file_sha(post/'report.json'),'before_sha256':file_sha(target/'before.json'),'evidence_sha256':file_sha(target/'slide_evidence.json'),
            'bindings_sha256':file_sha(target/'editor_slide_bindings.json')}
        atomic(intent_path,intent)
    for name,field in [('full-postimage/report.json','postimage_report_sha256'),('before.json','before_sha256'),('slide_evidence.json','evidence_sha256'),('editor_slide_bindings.json','bindings_sha256')]:
        if file_sha(target/name)!=intent[field]:raise Conflict('Prepared display recovery changed')
    imported=import_bindings_to_review(target,target/'editor_slide_bindings.json',folder,
        expected_version=intent['expected_version'],operation_id=intent['operation_id'])
    before=read_json(target/'before.json')
    with review.lock(payload['item']):
        rows,ctx=review.load(payload['item'])
        if (rows!=before['rows'] or ctx['paragraph_bindings']!=before['context']['paragraph_bindings']
                or ctx['timing_quality']!=before['context']['timing_quality']
                or ctx['groups'][:len(before['context']['groups'])]!=before['context']['groups']
                or any(ctx['visual_assets'].get(k)!=v for k,v in before['context']['visual_assets'].items())
                or any(ctx['occurrences'].get(k)!=v for k,v in before['context']['occurrences'].items())):
            raise Conflict('Display repair changed existing text, timing or attachments')
    proof={'schema_version':'media-layout-display-recovery.v1',**intent,'model_calls':0,'import':imported,
        'remaining_held':[e for e in original['held'] if e['event_id'] not in intent['added_event_ids']],
        'original_selected':original['selected'],'effective_selected':original['selected']+len(intent['added_event_ids'])}
    _check_import(review,payload['item'],target,proof)
    atomic(proof_path,proof)
    return _record(store,batch,slide['id'],proof,proof_path,original,h['calls'])


def _record(store,batch,slide_id,proof,proof_path,original,calls):
    with store.connection() as c:
        header=c.execute('SELECT * FROM media_ingest.batches WHERE id=%s FOR UPDATE',(batch,)).fetchone()
        current=c.execute('SELECT result FROM media_ingest.tasks WHERE id=%s FOR UPDATE',(slide_id,)).fetchone()['result']
        if current.get('display_recovery')==proof:return proof
        if header['desired']!='paused' or header['calls']!=calls or current!=original:
            raise Conflict('Original batch changed during model-free display repair')
        c.execute('UPDATE media_ingest.tasks SET result=%s WHERE id=%s',(Jsonb({**original,'display_recovery':proof}),slide_id))
        c.execute('INSERT INTO media_ingest.controls VALUES(%s,%s,%s,%s)',(batch,proof['operation_id'],Jsonb({'action':'layout-display-recovery','receipt_sha256':file_sha(proof_path),'model_calls':0}),header['revision']+1))
        c.execute('UPDATE media_ingest.batches SET revision=revision+1 WHERE id=%s',(batch,))
    return proof


def _check_import(review,item,target,proof):
    from backend.pipeline.slide_change_pilot import read_json
    before=read_json(target/'before.json');evidence=read_json(target/'slide_evidence.json')
    folder=review.folder(item);op=read_json(folder/'operations'/f"{proof['operation_id']}.json")
    if op['state']!='committed':raise Conflict('Display import did not commit')
    with review.lock(item):
        rows,ctx=review.load(item)
        if rows!=before['rows'] or ctx['paragraph_bindings']!=before['context']['paragraph_bindings']:
            raise Conflict('Applied display binding no longer matches Editor text/timing')
        for a in evidence['assets']:
            aid=a['asset_id'];current=ctx['visual_assets'].get(aid,{})
            if (current.get('image_sha256')!=a['image_sha256'] or current.get('svg_sha256')!=a['svg']['sha256']
                    or file_sha(folder/'assets'/aid/'original.png')!=a['image_sha256']
                    or file_sha(folder/'assets'/aid/'reconstruction.svg')!=a['svg']['sha256']):
                raise Conflict('Applied display asset proof changed')
        if any(o['event_id'] not in ctx['occurrences'] or ctx['occurrences'][o['event_id']]['asset_id']!=o['asset_id'] for o in evidence['occurrences']):
            raise Conflict('Applied display occurrence missing')
