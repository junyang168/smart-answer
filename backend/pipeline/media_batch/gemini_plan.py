"""One manifest planner for single/multiple Gemini recordings. No model calls."""
from pathlib import Path
import json
from psycopg.types.json import Jsonb
from .store import key, Conflict
from .runtime import file_sha, storage_guards
from .planner import probe, pcm_identity
from backend.api.sc_api.transcript_review import ReviewStore, digest, read
from backend.pipeline.gemini_review import empty_snapshot

PIPELINE='gemini-transcript-v1'
STAGES=('audio','transcribe','flash','timing','speakers','repetitions','layout','media','editor','slides','transcript_refinement','delivery')


def implementation():
    code=Path(__file__).resolve().parents[1]
    files=['transcript_gemini_audio.py','transcript_gemini_proofreading.py','transcript_proofreading_layout.py',
           'transcript_speaker_label_cleanup.py','transcript_punctuation.py',
           'transcript_word_timing.py','gemini_review.py','media_operations.py','media_model_calls.py',
           'original_slide_extraction.py','original_slide_runner.py','slide_material_source.py','slide_material_resolution.py','slide_material_adoption.py','slide_refresh.py','slide_binding_refresh.py','slide_explanation_bindings.py','slide_pilot_models.py','editor_slide_runner.py','slide_editor_alignment.py','slide_fidelity_policy.py',
           'media_batch/process.py','media_batch/__main__.py','media_batch/refinement.py',
           'transcript_slide_refinement.py','transcript_correction_contract.py','source_projection.py','policies/slide_transcript_refinement_v1.txt','policies/slide_transcript_refinement_v2.txt','policies/slide_transcript_refinement_v3.txt','policies/slide_transcript_refinement_v4.txt','policies/slide_transcript_refinement_v5.txt','policies/slide_transcript_refinement_v6.txt',
           'media_batch/gemini_plan.py','media_batch/gemini_stages.py','media_batch/gemini_media.py',
           'media_batch/runtime.py','media_batch/worker.py','media_batch/store.py','media_batch/engineering_recovery.py',
           'media_batch/costs.py','codex_subscription_client.py','subscription_process.py','media_flash_subscription.py','agy_subscription_client.py',
           'media_batch/service.py','media_batch/runtime_snapshot.py',
           'media_batch/runtime_storage.py','media_batch/layout_recovery.py','editor_slide_display.py','slide_source_ink.py',
           'media_call_mirror.py','scripture_slide_references.py','scripture_reference_materials.py',
           'media_batch/timeout_recovery.py','media_batch/credit_recovery.py',
           '../api/sc_api/transcript_review.py','../api/sc_api/slide_review_policy.py','slide_visual_evidence.py','slide_model_response.py']
    return key({name:file_sha(code/name) for name in files})


def create(store, manifest, config, actor):
    if isinstance(manifest,(str,Path)):manifest=json.loads(Path(manifest).read_text())
    if manifest.get('schema_version')!='gemini-media-jobs.v1' or not manifest.get('jobs'):
        raise ValueError('Expected a nonempty gemini-media-jobs.v1 manifest')
    if config['budget_usd']<=0 or config['max_calls']<=0:raise ValueError('Explicit bounded budget required')
    cfg={**config,'slide_material_policy':'original-png-markdown.v1','pipeline':PIPELINE,'actor':actor,'mode':'gemini','profile':PIPELINE}
    for k in ('artifact_root','review_root','media_root','capacity_root'):
        cfg[k]=str(Path(cfg[k]).resolve())
    cfg['storage_guards']=storage_guards(cfg)
    cfg.setdefault('ssd_reserve_gib',0);cfg.setdefault('internal_reserve_gib',1);cfg.setdefault('working_set_gib',15)
    cfg['implementation']=implementation()
    cfg['models']={'asr':'gemini-3.5-transcribe','audio_review':'gemini-3.8-flash','text':'gpt-6.1-sol'}
    review=ReviewStore(Path(cfg['review_root']));prepared=[];seen=set()
    for job in manifest['jobs']:
        item=job['item'];review.folder(item)
        if item in seen:raise ValueError('Duplicate item in manifest')
        seen.add(item)
        source=Path(job['source']).resolve(strict=True)
        before=source.stat();sha=file_sha(source)
        if sha!=job['source_sha256'] or before.st_mtime_ns!=source.stat().st_mtime_ns:
            raise ValueError('Source SHA/version mismatch')
        if source.is_relative_to(Path(cfg['artifact_root'])):raise ValueError('Source must be outside artifacts')
        pr=probe(source);video=any(s['codec_type']=='video' for s in pr['streams'])
        if video and abs(float(pr['format'].get('start_time',0)))>.001:
            raise ValueError('Nonzero video origin requires a verified mapping')
        wanted=list(job.get('deliverables',['editor_draft','playback','slides','transcript_refinement']))
        if 'editor_draft' in wanted and 'slides' in wanted and 'transcript_refinement' not in wanted:wanted.append('transcript_refinement')
        if not wanted or set(wanted)-{'rough','editor_draft','playback','slides','candidate','transcript_refinement'}:
            raise ValueError('Unsupported deliverables')
        if 'transcript_refinement' in wanted and not set(wanted)&{'editor_draft','slides'}:raise ValueError('Use refinement-only process planning for existing Editor')
        if len(wanted)!=len(set(wanted)):raise ValueError('Duplicate deliverables')
        if not set(wanted)&{'rough','editor_draft','candidate'} and len(wanted)>1 and set(wanted)!={'slides','transcript_refinement'}:
            raise ValueError('Plan existing-Editor supplements one deliverable at a time')
        adoption=job.get('adoption','initialize_empty_draft' if 'editor_draft' in wanted else 'register_candidate' if 'candidate' in wanted else 'none')
        expected_adoption='initialize_empty_draft' if 'editor_draft' in wanted else 'register_candidate' if 'candidate' in wanted else 'none'
        if adoption!=expected_adoption:raise ValueError('Adoption mode contradicts requested deliverables')
        if 'candidate' in wanted and set(wanted)!={'candidate','playback'}:
            raise ValueError('Candidate registration requires playback and cannot promise Editor/slides')
        if 'rough' in wanted and len(wanted)>1 and set(wanted)!={'slides','transcript_refinement'}:raise ValueError('Rough-only cannot promise Editor delivery')
        if 'editor_draft' in wanted and 'playback' not in wanted:raise ValueError('Editor requires verified playback')
        _,meta=review.meta(item)
        with review.lock(item):
            review.require(actor,item)
            if not review.permissions(actor).intersection({'write_owned_item','write_any_item'}):
                raise PermissionError('Pipeline actor needs write permission')
            if meta.get('assigned_to') and meta['assigned_to']!=actor:
                raise PermissionError('Item belongs to another actor')
            empty=empty_snapshot(review,item,actor) if 'editor_draft' in wanted else None
            expected_version=None
            if 'editor_draft' not in wanted and ('slides' in wanted and video or
                wanted==['playback'] and (review.folder(item)/'context.json').exists()):
                review.require(actor,item,write=True,epoch=meta.get('assignment_epoch'))
                rows,ctx=review.load(item);expected_version=digest(review.document_value(rows,ctx))
                if job.get('expected_version')!=expected_version:raise Conflict('Expected Editor version required')
        # Separate read-only catalog protection also covers worktree preview destinations.
        catalog=Path(cfg.get('catalog_root',cfg['review_root']))
        if 'editor_draft' in wanted and catalog.resolve()!=review.root.resolve():
            for sub in ('script','script_patched','script_review','script_published'):
                value=read(catalog/sub/f'{item}.json')
                if value not in (None,[],{}):raise Conflict('Existing catalog manuscript is protected')
        v=next((s for s in pr['streams'] if s['codec_type']=='video'),{})
        info=dict(name=item,source=str(source),source_sha=sha,bytes=before.st_size,
                  duration=float(pr['format']['duration']),video=video,width=v.get('width',0),height=v.get('height',0),pcm_sha=pcm_identity(source))
        binding=key([PIPELINE,cfg['implementation'],cfg.get('speaker_name'),cfg['models'],cfg['aligner_python'],item,sha,wanted,empty,expected_version,cfg['review_root'],cfg['media_root']])
        prepared.append(dict(item=item,info=info,binding=binding,wanted=wanted,empty=empty,
                             expected_version=expected_version,recording='R-'+key([item,sha])[:24]))
    with store.connection() as c:
        for entry in prepared:
            known=c.execute('SELECT id,source_sha FROM media_ingest.recordings WHERE item=%s',(entry['item'],)).fetchone()
            if known:
                if known['source_sha']!=entry['info']['source_sha']:raise Conflict('Existing recording source differs; explicit source reconciliation required')
                entry['recording']=known['id']
    cfg['scope']=prepared
    batch=store.batch(cfg)
    with store.connection() as c:
        for entry in prepared:
            info=entry['info'];rid=entry['recording']
            prior=c.execute('SELECT * FROM media_ingest.recordings WHERE item=%s FOR UPDATE',(entry['item'],)).fetchone()
            if prior:
                if prior['source_sha']!=info['source_sha']:raise Conflict('Existing recording source differs; explicit source reconciliation required')
                rid=prior['id']
            else:
                c.execute('INSERT INTO media_ingest.recordings(id,item,source_sha,info) VALUES(%s,%s,%s,%s)',
                          (rid,entry['item'],info['source_sha'],Jsonb(info)))
            c.execute('INSERT INTO media_ingest.assets(sha,recording,info) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
                      (info['source_sha'],rid,Jsonb(info)))
            out=Path(cfg['artifact_root'])/rid/entry['binding'][:24]
            payload=dict(recording=rid,item=entry['item'],info=info,out=str(out),config=cfg,
                         wanted=entry['wanted'],empty=entry['empty'],expected_version=entry['expected_version'])
            ids={}
            if set(entry['wanted']) & {'editor_draft','rough','candidate'}:
                phases=STAGES[:2] if 'rough' in entry['wanted'] else STAGES[:7]
                for stage in phases:
                    deps=[] if stage=='audio' else [ids[phases[phases.index(stage)-1]]]
                    ids[stage]=store.task(c,batch,rid,stage,'all',key([entry['binding'],stage]),payload,deps)
            if 'playback' in entry['wanted']:
                ids['media']=store.task(c,batch,rid,'media','all',key([entry['binding'],'media']),payload)
            if 'editor_draft' in entry['wanted']:
                ids['editor']=store.task(c,batch,rid,'editor','all',key([entry['binding'],'editor']),payload,[ids['layout'],ids['media']])
            if 'candidate' in entry['wanted']:
                ids['candidate']=store.task(c,batch,rid,'candidate','all',key([entry['binding'],'candidate']),payload,[ids['layout'],ids['media']])
            if 'slides' in entry['wanted']:
                ids['slides']=store.task(c,batch,rid,'slides','all',key([entry['binding'],'slides']),payload,[ids['editor']] if 'editor' in ids else [])
            if 'transcript_refinement' in entry['wanted']:
                deps=[ids['slides']] if 'slides' in ids else [ids['editor']]
                ids['transcript_refinement']=store.task(c,batch,rid,'transcript_refinement','all',key([entry['binding'],'transcript_refinement']),payload,deps)
            store.task(c,batch,rid,'delivery','all',key([entry['binding'],'delivery']),payload,list(ids.values()))
    return batch


def accept(store,batch):
    """Activating the planned work is separate from read-only plan creation."""
    with store.connection() as c:
        row=c.execute('SELECT config FROM media_ingest.batches WHERE id=%s',(batch,)).fetchone()
        if not row:raise KeyError(batch)
        cfg=row['config']
        if cfg.get('pipeline')!=PIPELINE:return
        for e in cfg['scope']:
            identity=(cfg['review_root'],e['item'])
            c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(key(identity),))
            prior=c.execute('SELECT value FROM media_ingest.pipeline_heads WHERE root=%s AND item=%s FOR UPDATE',identity).fetchone()
            if prior and prior['value'].get('batch')==batch:continue
            if prior:
                # Do not steal another accepted plan, even if this batch is newer.
                unfinished=c.execute("SELECT 1 FROM media_ingest.tasks t JOIN media_ingest.batch_tasks b ON b.task=t.id WHERE b.batch=%s AND t.state<>'complete' LIMIT 1",(prior['value']['batch'],)).fetchone()
                if unfinished and not set(e['wanted'])<={'playback','slides','transcript_refinement'}:
                    raise Conflict('Another current plan still has unmet requirements')
                if prior['value']['source_sha256']!=e['info']['source_sha']:raise Conflict('Source switch requires reconciliation')
            def references(owner, wanted):
                refs={}
                names={'editor_draft':'editor','playback':'media','slides':'slides','rough':'transcribe','candidate':'candidate','transcript_refinement':'transcript_refinement'}
                for want in wanted:
                    root=c.execute("SELECT t.id FROM media_ingest.tasks t JOIN media_ingest.batch_tasks b ON b.task=t.id WHERE b.batch=%s AND t.payload->>'item'=%s AND t.stage=%s",
                                   (owner,e['item'],names[want])).fetchone()
                    if not root:raise Conflict('Plan is missing a required delivery task')
                    tasks=c.execute('WITH RECURSIVE needed(id) AS (SELECT %s::text UNION SELECT unnest(t.dependencies) FROM media_ingest.tasks t JOIN needed n ON n.id=t.id) SELECT id FROM needed',
                                    (root['id'],)).fetchall()
                    refs[want]={'batch':owner,'task':root['id'],'tasks':sorted(t['id'] for t in tasks)}
                return refs
            deliveries={}
            if prior:
                deliveries=prior['value'].get('deliveries') or references(prior['value']['batch'],prior['value']['wanted'])
                replacing=set(deliveries)&set(e['wanted'])
                replacing_tasks=[deliveries[w]['task'] for w in replacing]
                if replacing_tasks and c.execute("SELECT 1 FROM media_ingest.tasks WHERE id=ANY(%s) AND state IN ('running','unknown_outcome') LIMIT 1",(replacing_tasks,)).fetchone():
                    raise Conflict('Current delivery has a live or unresolved worker')
                if replacing_tasks and c.execute("SELECT 1 FROM media_ingest.calls WHERE task=ANY(%s) AND state='unknown' LIMIT 1",(replacing_tasks,)).fetchone():
                    raise Conflict('Current delivery has an unresolved model call')
            if prior:
                # Current requirements use replacement roots; immutable old task history stays in its batch.
                for want in set(deliveries)-set(e['wanted']):
                    deliveries[want]={**deliveries[want],'tasks':[t for t in deliveries[want]['tasks'] if t not in replacing_tasks]}
            deliveries.update(references(batch,e['wanted']))
            final=c.execute("SELECT t.id FROM media_ingest.tasks t JOIN media_ingest.batch_tasks b ON b.task=t.id WHERE b.batch=%s AND t.payload->>'item'=%s AND t.stage='delivery'",
                            (batch,e['item'])).fetchone()['id']
            value={'batch':batch,'pipeline':PIPELINE,'source_sha256':e['info']['source_sha'],
                   'wanted':sorted(deliveries),'recording':e['recording'],'deliveries':deliveries,
                   'task_ids':sorted({final}|{task for ref in deliveries.values() for task in ref['tasks']})}
            if prior and 'editor_draft' not in e['wanted'] and 'delivered_document_marker' in prior['value']:
                value['delivered_document_marker']=prior['value']['delivered_document_marker']
            c.execute('INSERT INTO media_ingest.pipeline_heads(root,item,value) VALUES(%s,%s,%s) ON CONFLICT(root,item) DO UPDATE SET value=EXCLUDED.value,revision=media_ingest.pipeline_heads.revision+1,updated_at=now()',(*identity,Jsonb(value)))
