"""One durable command for planning, execution and verified Editor delivery."""
import fcntl
from pathlib import Path
from psycopg.types.json import Jsonb
from .store import key,Conflict
from .runtime import storage_guards
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha


def create_refresh(store,manifest,config,actor):
    from .gemini_plan import PIPELINE,implementation
    from backend.pipeline.slide_refresh import prepare
    jobs=manifest.get('jobs')
    if not jobs or len({j['item'] for j in jobs})!=len(jobs):raise ValueError('Expected nonempty unique slide-refresh jobs')
    if config['max_calls']<=0 or config['budget_usd']<=0:raise ValueError('Finite model limits required')
    cfg={**config,'pipeline':PIPELINE,'mode':'gemini','profile':'slide-refresh.v1','actor':actor,
        'implementation':implementation(),'slide_material_policy':'original-png-markdown.v1'}
    for name in ('artifact_root','review_root','media_root','capacity_root'):cfg[name]=str(Path(cfg[name]).resolve())
    cfg['storage_guards']=storage_guards(cfg)
    cfg.setdefault('ssd_reserve_gib',0);cfg.setdefault('internal_reserve_gib',1);cfg.setdefault('working_set_gib',4)
    prepared=[]
    for job in jobs:
        out=Path(cfg['artifact_root'])/key(job)[:24]
        if job.get('refresh_explanations'):
            from backend.pipeline.slide_binding_refresh import prepare as prepare_bindings
            options={}
            if job.get('multi_paragraph') or job.get('explanation_event_ids') is not None:
                if not isinstance(job.get('multi_paragraph',False),bool):raise ValueError('multi_paragraph must be boolean')
                options={'multi_paragraph':job.get('multi_paragraph',False),'event_ids':job.get('explanation_event_ids')}
                for name in ('alignment_batch_size','maintenance_authority'):
                    if name in job:options[name]=job[name]
            plan=prepare_bindings(cfg['review_root'],job['item'],out,actor,**options)
        else:
            plan=prepare(cfg['review_root'],job['item'],out,actor,source_run=job.get('source_run'),reuse_materials=job.get('reuse_materials'))
        if job.get('complete_scripture_markdown'):
            from backend.pipeline.scripture_reference_materials import prepare as prepare_scripture
            prepare_scripture(cfg['review_root'],job['item'],out/'scripture',actor)
        with store.connection() as c:
            prior=c.execute('SELECT id,source_sha FROM media_ingest.recordings WHERE item=%s',(job['item'],)).fetchone()
        if plan['source_video_sha256']:sha=plan['source_video_sha256']
        elif prior:sha=prior['source_sha']
        elif job.get('refresh_explanations'):
            evidence=read_json(out/'evidence/slide_evidence.json')
            image_shas={a['asset_id']:a['image_sha256'] for a in evidence['assets']}
            sha=key([job['item'],[(e['event_id'],image_shas[e['asset_id']]) for e in evidence['occurrences']]])
        else:sha=key([job['item'],[(e['event_id'],e['image_sha256']) for e in plan['events']]])
        if prior and plan['source_video_sha256'] and prior['source_sha']!=sha:raise Conflict('Recording source differs')
        info={'source_sha':sha,'source':str(out/'refresh-plan.json'),'source_snapshot_sha256':file_sha(out/'refresh-plan.json'),'video':True,'duration':0,'bytes':0,
              'source_identity_kind':'video_sha256' if plan['source_video_sha256'] else 'existing_png_set'}
        prepared.append({'item':job['item'],'info':info,'recording':prior['id'] if prior else 'R-'+key([job['item'],sha])[:24],
                         'wanted':['slides'],'out':str(out),'binding':key(plan),
                         'slide_binding_refresh':bool(job.get('refresh_explanations')),
                         'complete_scripture_markdown':bool(job.get('complete_scripture_markdown'))})
    cfg['scope']=prepared;batch=store.batch(cfg)
    with store.connection() as c:
        for e in prepared:
            c.execute('INSERT INTO media_ingest.recordings(id,item,source_sha,info) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                      (e['recording'],e['item'],e['info']['source_sha'],Jsonb(e['info'])))
            payload={**e,'config':cfg,'slide_refresh':True}
            tid=store.task(c,batch,e['recording'],'slides','refresh',e['binding'],payload)
            store.task(c,batch,e['recording'],'delivery','refresh',key([e['binding'],'delivery']),payload,[tid])
    return batch


def process(store,manifest_path,config_path,out,actor,workers=4):
    from .worker import run
    from .gemini_plan import create
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=True)
    request={'manifest_sha256':file_sha(Path(manifest_path)),'config_sha256':file_sha(Path(config_path)),'actor':actor}
    with (out/'process.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        checkpoint=out/'process.json'
        if checkpoint.exists():
            saved=read_json(checkpoint)
            if saved['request']!=request:raise Conflict('Process input/config changed; original budget and batch remain bound')
            batch=saved['batch']
        else:
            manifest=read_json(Path(manifest_path));config={**read_json(Path(config_path)),'artifact_root':str(out/'artifacts')}
            if manifest.get('schema_version')=='slide-refresh-jobs.v1':batch=create_refresh(store,manifest,config,actor)
            elif manifest.get('schema_version')=='gemini-media-jobs.v1':
                if all(j.get('deliverables')==['transcript_refinement'] for j in manifest.get('jobs',[])):
                    from .refinement import create as create_refinement
                    batch=create_refinement(store,manifest,config,actor)
                else:batch=create(store,manifest,config,actor)
            else:raise ValueError('Unsupported media manifest')
            save_json(checkpoint,{'schema_version':'media-process.v1','request':request,'batch':batch})
        # Existing reconciliation preserves unknown calls and live worker leases.
        store.reconcile(batch)
        from .timeout_recovery import uncovered_sql
        with store.connection() as c:
            c.execute(f"""UPDATE media_ingest.tasks t SET state='pending',error=NULL,updated_at=now()
                FROM media_ingest.batch_tasks bt WHERE bt.task=t.id AND bt.batch=%s AND t.state='interrupted'
                AND NOT EXISTS (SELECT 1 FROM media_ingest.calls m WHERE m.task=t.id AND {uncovered_sql('m')})""",(batch,))
        snapshot=run(store,batch,workers,drain=True)
        with store.connection() as c:
            tasks=c.execute("SELECT t.payload,t.state,t.result FROM media_ingest.tasks t JOIN media_ingest.batch_tasks b ON b.task=t.id WHERE b.batch=%s AND t.stage='slides'",(batch,)).fetchall()
        from backend.pipeline.slide_refresh import verify_delivery
        deliveries=[verify_delivery(t['result']) for t in tasks if t['state']=='complete' and t['payload'].get('slide_refresh')]
        from backend.pipeline.slide_refresh import delivery_result
        for task in tasks:
            if task['state']=='complete' and not task['payload'].get('slide_refresh') and not task['result'].get('not_applicable'):
                deliveries.append(delivery_result(Path(task['payload']['config']['review_root']),task['payload']['item'],task['result'].get('selected',0)))
        with store.connection() as c:
            completed=c.execute("SELECT t.payload,t.result FROM media_ingest.tasks t JOIN media_ingest.batch_tasks b ON b.task=t.id WHERE b.batch=%s AND t.stage='delivery' AND t.state='complete'",(batch,)).fetchall()
        for task in completed:
            if task['payload'].get('slide_refresh'):continue
            receipt=task['result']
            for value in receipt['receipts'].values():
                if file_sha(Path(value['path']))!=value['sha256']:raise Conflict('Delivered artifact changed')
            if receipt.get('editor_version'):
                from backend.api.sc_api.transcript_review import ReviewStore
                review=ReviewStore(Path(task['payload']['config']['review_root']))
                review.version(*review.load(task['payload']['item']),receipt['editor_version'])
        return {'batch':batch,'snapshot':snapshot,'deliveries':deliveries}


def execute(stage,payload):
    from .gemini_plan import implementation
    from backend.pipeline.slide_refresh import execute as refresh,verify_delivery
    if payload['config']['implementation']!=implementation():
        from .engineering_recovery import verify
        verify(payload,implementation())
    out=Path(payload['out'])
    if stage=='slides':
        if payload.get('slide_binding_refresh'):
            from backend.pipeline.slide_binding_refresh import execute as refresh_bindings
            result=refresh_bindings(read_json(out/'refresh-plan.json'),out,max_calls=payload['config']['max_calls'],
                budget_usd=payload['config']['budget_usd'],offline=payload['config'].get('offline',False))
            if payload.get('complete_scripture_markdown'):
                from backend.pipeline.scripture_reference_materials import execute as complete_scripture
                result={**result,'scripture_markdown':complete_scripture(read_json(out/'scripture/plan.json'),out/'scripture',
                    max_calls=payload['config']['max_calls'],budget_usd=payload['config']['budget_usd'])}
                save_json(out/'slides-receipt.json',result)
            return result
        return refresh(read_json(out/'refresh-plan.json'),out,max_calls=payload['config']['max_calls'],
                       budget_usd=payload['config']['budget_usd'],offline=payload['config'].get('offline',False))
    if stage=='delivery':
        result=verify_delivery(read_json(out/'slides-receipt.json'))
        save_json(out/'delivery-receipt.json',result);return result
    raise ValueError('Unsupported slide refresh stage')
