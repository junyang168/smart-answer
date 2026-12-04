"""Existing-Editor refinement planning shares the normal process/worker/runtime."""
from pathlib import Path
from psycopg.types.json import Jsonb
from .store import key,Conflict
from .runtime import storage_guards
from .gemini_plan import PIPELINE,implementation
from backend.pipeline.transcript_slide_refinement import prepare
from backend.api.sc_api.transcript_review import ReviewStore,digest


def create(store,manifest,config,actor):
    if not manifest.get('jobs') or any(j.get('deliverables')!=['transcript_refinement'] for j in manifest['jobs']):raise ValueError('Expected refinement-only jobs')
    if config['max_calls']<=0 or config['budget_usd']<=0:raise ValueError('Finite limits required')
    cfg={**config,'pipeline':PIPELINE,'mode':'gemini','profile':'transcript-refinement.v1','actor':actor,'implementation':implementation()}
    for name in ('artifact_root','review_root','media_root','capacity_root'):cfg[name]=str(Path(cfg[name]).resolve())
    cfg['storage_guards']=storage_guards(cfg);cfg.setdefault('ssd_reserve_gib',0);cfg.setdefault('internal_reserve_gib',1);cfg.setdefault('working_set_gib',4)
    scope=[]
    for job in manifest['jobs']:
        if any(e['item']==job['item'] for e in scope):raise ValueError('Duplicate item')
        out=Path(cfg['artifact_root'])/key(job)[:24]
        p=prepare(cfg['review_root'],job['item'],out,actor,job['expected_version'],mode=job.get('mode','apply_approved'),
                  paragraph_ids=job.get('paragraph_ids'),reuse=job.get('reuse_generation'))
        with store.connection() as c:prior=c.execute('SELECT id,source_sha FROM media_ingest.recordings WHERE item=%s',(job['item'],)).fetchone()
        original_sha=p.get('source_video_sha256')
        if prior and original_sha and prior['source_sha']!=original_sha:raise Conflict('Existing recording differs from Editor source')
        source_sha=prior['source_sha'] if prior else original_sha or key([job['item'],p['rows_sha256']])
        info={'source_sha':source_sha,'source':str(out/'refinement-plan.json'),'duration':0,'bytes':0,'video':False,'source_identity_kind':'video_sha256' if original_sha else 'existing_editor'}
        scope.append({'item':job['item'],'recording':prior['id'] if prior else 'R-'+key([job['item'],source_sha])[:24],
                      'info':info,'out':str(out),'binding':key(p),'wanted':['transcript_refinement'],'refinement_only':True,
                      'expected_version':job['expected_version']})
    cfg['scope']=scope;batch=store.batch(cfg)
    with store.connection() as c:
        for e in scope:
            c.execute('INSERT INTO media_ingest.recordings(id,item,source_sha,info) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                      (e['recording'],e['item'],e['info']['source_sha'],Jsonb(e['info'])))
            payload={**e,'config':cfg};tid=store.task(c,batch,e['recording'],'transcript_refinement','all',key([e['binding'],'transcript_refinement']),payload)
            store.task(c,batch,e['recording'],'delivery','all',key([e['binding'],'delivery']),payload,[tid])
    return batch


def execute(payload):
    from backend.pipeline.transcript_slide_refinement import prepare,execute as refine
    from backend.pipeline.slide_change_pilot import read_json
    cfg=payload['config'];out=Path(payload['out']);path=out/'refinement-plan.json'
    receipt=out/'refinement-receipt.json'
    if receipt.exists():
        from backend.pipeline.transcript_slide_refinement import verify_delivery
        return verify_delivery(read_json(receipt))
    if path.exists():plan=read_json(path)
    else:
        review=ReviewStore(Path(cfg['review_root']));rows,c=review.load(payload['item'])
        expected=digest(review.document_value(rows,c))
        # For fresh deliveries, consume their actual committed postimage.
        parent=out/'slides-receipt.json' if 'slides' in payload['wanted'] else out/'editor-receipt.json'
        if parent.exists():
            prior=read_json(parent)
            if prior.get('version') and prior['version']!=expected:raise Conflict('Parent Editor postimage drift')
        else:
            review.version(rows,c,payload.get('expected_version'))
        from backend.pipeline.slide_material_source import build_slide_material_package
        package=build_slide_material_package(review.root,payload['item'])
        if not package['events']:
            from .runtime import atomic
            result={'schema_version':'transcript-refinement-receipt.v1','root':str(review.root),'item':payload['item'],'version':expected,
                'status':'no_eligible_slide','checked':0,'applied':0,'issues':0,'operation_id':None,'explanations':0,'events':package['stats']['event_count'],'slide_pending':package['stats']['pending_event_count']}
            atomic(receipt,result);return result
        meta=review.meta(payload['item'])[1]
        if not meta.get('assigned_to'):
            claimed=review.claim(cfg['actor'],payload['item'],{'version':expected,'operation_id':'claim-refinement-'+key([payload['item'],expected])[:28],'action':'claim'})
            expected=claimed['version']
        plan=prepare(cfg['review_root'],payload['item'],out,cfg['actor'],expected,mode=cfg.get('refinement_mode','apply_approved'))
    return refine(plan,out,max_calls=cfg['max_calls'],budget_usd=cfg['budget_usd'])
