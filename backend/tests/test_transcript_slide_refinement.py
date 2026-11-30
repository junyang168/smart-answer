import copy
import hashlib
import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_media_batch import store
from backend.tests.test_slide_explanation_bindings import legacy_import
from backend.pipeline import transcript_slide_refinement as flow
from backend.pipeline.transcript_correction_contract import SCHEMA,REVIEW_SCHEMA,REVIEW,packet,validate,postimage
from backend.pipeline.slide_change_pilot import object_sha,read_json,save_json,file_sha
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.api.sc_api.transcript_review import digest,ReviewError


def proof(request,answer):
    raw={'model':'gpt-6.1-sol','transport':'codex_subscription','status':'completed','answer':answer}
    return {'request':request,'raw':raw,'request_sha256':object_sha(request),'response_sha256':object_sha(raw)}

def record(case,old,new,*,decision='approve',issues=None):
    answer={'proposals':[{'old':old,'new':new,'occurrence':1,'reason':'correct local recognition error','slide_event_ids':[case['events'][0]['event_id']]}], 'issues':issues or []}
    generation=proof({'model':'gpt-6.1-sol','policy':flow.POLICY,'payload':packet(case),'prompt':flow.PROMPT_PATH.read_text(),'schema':SCHEMA,
                      'image_sha256s':[e['image_sha256'] for e in case['events']]},answer)
    a=validate(answer,case);after=postimage(case['target_paragraph']['text'],a['proposals'])
    payload={**packet(case),'candidate':a,'postimage':after,'postimage_sha256':hashlib.sha256(after.encode()).hexdigest()}
    review=proof({'model':'gpt-6.1-sol','payload':payload,'prompt':flow.REVIEW,'schema':REVIEW_SCHEMA,'image_sha256s':[e['image_sha256'] for e in case['events']]},
        {'postimage_sha256':payload['postimage_sha256'],'unchanged_preserved':True,
         'edit_verdicts':[{'id':'edit-1','decision':decision,'reason':'independently checked'}],
         'issue_verdicts':[{'id':'issue-'+str(i+1),'decision':'needs_human','reason':'unresolved alternatives'} for i in range(len(issues or []))]})
    return {'case':case,'generation':generation,'review':review}


def prepared(setup,tmp_path):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    out=tmp_path/'refine';plan=flow.prepare(root,'講道 test',out,'a',digest(store.document_value(rows,c)))
    case=plan['cases'][0];text=case['target_paragraph']['text'];old=text[:1];new='改' if old!='改' else '修'
    r=record(case,old,new)
    cert={'schema_version':'transcript-correction-certificate.v1','policy':flow.POLICY,'item':plan['item'],
        'operation_id':'refinement-test-operation','version':plan['version'],'rows_sha256':plan['rows_sha256'],
        'context_sha256':plan['context_sha256'],'epoch':plan['epoch'],'records':[r],'mode':'apply_approved'}
    return store,root,out,plan,cert,pid


def test_commit_preserves_alignment_automatic_slides_unrelated_rows_and_old_holds(setup,tmp_path):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path)
    rows,c=store.load(plan['item']);before=build_slide_material_package(root,plan['item'])
    result=flow.apply(store,plan,cert,cert['operation_id'])
    after=build_slide_material_package(root,plan['item']);newrows,newc=store.load(plan['item'])
    assert result['applied']==1 and result['explanations']==before['stats']['explanation_bound_count']
    assert after['stats']['pending_event_count']==before['stats']['pending_event_count']
    assert all(e['paragraph_bindings'] for e in after['events'] if e['event_id']=='e-00')
    assert newrows[1:]==rows[1:] and newc['visual_assets']==c['visual_assets']
    assert (newc.get('timing_quality') or {}).get('source_holds')==(c.get('timing_quality') or {}).get('source_holds')
    assert flow.apply(store,plan,cert,cert['operation_id'])==result
    assert len(list((store.folder(plan['item'])/'corrections').glob('*.json')))==1


def test_commit_rejects_stale_editor_without_overwriting(setup,tmp_path):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path)
    d=store.document('a',plan['item']);store.mutate('a',plan['item'],{'version':d['version'],'epoch':d['epoch'],'operation_id':'another-editor-change','operations':[{'kind':'text','id':pid,'text':'新稿'}]})
    before=store.document('a',plan['item'])
    with pytest.raises(ReviewError):flow.apply(store,plan,cert,cert['operation_id'])
    assert store.document('a',plan['item'])['version']==before['version']


def test_tampered_certificate_cannot_renew_explanation_or_auto_status(setup,tmp_path):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path);flow.apply(store,plan,cert,cert['operation_id'])
    path=store.folder(plan['item'])/'corrections'/(cert['operation_id']+'.json');bad=read_json(path)
    bad['records'][0]['review']['raw']['answer']['edit_verdicts'][0]['decision']='reject';save_json(path,bad)
    after=build_slide_material_package(root,plan['item'])
    assert next(e for e in after['events']+after['pending_events'] if e['event_id']=='e-00').get('explanation_binding') is None


def test_rejected_model_edit_is_not_written_or_sent_to_human(setup,tmp_path):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path)
    cert['records'][0]['review']['raw']['answer']['edit_verdicts'][0]['decision']='reject'
    cert['records'][0]['review']['response_sha256']=object_sha(cert['records'][0]['review']['raw'])
    before,_=store.load(plan['item']);result=flow.apply(store,plan,cert,cert['operation_id']);after,c=store.load(plan['item'])
    assert result['applied']==0 and not result['issues'] and after==before


def test_soft_deleted_text_is_preserved_and_cannot_be_crossed():
    edit={'start':2,'end':4,'new':'合同'}
    assert flow.raw_replacement('甲~~隱藏~~普通','甲\n普通',[edit])=='甲~~隱藏~~合同'
    with pytest.raises(ValueError):flow.raw_replacement('甲~~隱藏~~普通','甲\n普通',[{'start':0,'end':3,'new':'改'}])


def test_generation_and_review_must_use_same_png_and_full_postimage(setup,tmp_path):
    *_,cert,pid=prepared(setup,tmp_path)
    r=cert['records'][0];r['review']['request']['image_sha256s']=['0'*64]
    r['review']['request_sha256']=object_sha(r['review']['request'])
    with pytest.raises(ValueError,match='PNG'):flow.verify_case_record(r)

def test_commit_then_lost_outer_receipt_replays_without_model_call_or_second_revision(setup,tmp_path,monkeypatch):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path);calls=[]
    def fake(out,case,prompt,schema,stage,payload,max_calls,budget_usd):
        calls.append(stage);r=record(case,case['target_paragraph']['text'][:1],'改')
        return r['generation'] if stage=='generate' else r['review']
    monkeypatch.setattr(flow,'model_call',fake)
    result=flow.execute(plan,out,max_calls=2,budget_usd=1);revision=store.load(plan['item'])[1]['revision']
    (out/'refinement-receipt.json').unlink()
    assert flow.execute(plan,out,max_calls=2,budget_usd=1)==result
    assert calls==['generate','review'] and store.load(plan['item'])[1]['revision']==revision


def test_critical_issue_retains_original_hold_and_withholds_oral_binding_until_human(setup,tmp_path):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path);case=cert['records'][0]['case'];old=case['target_paragraph']['text'][:1]
    q={'old':old,'occurrence':1,'reason':'two plausible readings','slide_event_ids':[case['events'][0]['event_id']]}
    cert['records']=[record(case,old,'改',decision='needs_human',issues=[])]
    result=flow.apply(store,plan,cert,cert['operation_id']);rows,c=store.load(plan['item'])
    assert result['applied']==0 and result['issues']==1
    package=build_slide_material_package(root,plan['item']);e=next(e for e in package['events'] if e['event_id']=='e-00')
    assert e['explanation_binding'] and not e['paragraph_bindings'] and e['explanation_status']=='withheld_source'
    issue=c['transcript_refinement']['issues'][0];d=store.document('a',plan['item'])
    store.mutate('a',plan['item'],{'version':d['version'],'epoch':d['epoch'],'operation_id':'human-keep-original-issue',
        'operations':[{'kind':'resolve_transcript_refinement_issue','id':issue['id'],'decision':'keep_original'}]})
    assert next(e for e in build_slide_material_package(root,plan['item'])['events'] if e['event_id']=='e-00')['paragraph_bindings']


def test_single_process_command_refines_existing_editor_without_audio_or_video(store,setup,tmp_path,monkeypatch):
    from backend.pipeline.media_batch import worker
    from backend.pipeline.media_batch.gemini_plan import accept
    from backend.pipeline.media_batch.gemini_stages import execute
    from backend.pipeline.media_batch.process import process
    s,root,out,plan,cert,pid=prepared(setup,tmp_path);calls=[]
    def fake(out,case,prompt,schema,stage,payload,max_calls,budget_usd):
        calls.append(stage);r=record(case,case['target_paragraph']['text'][:1],'改')
        return r['generation'] if stage=='generate' else r['review']
    def inline(queue,batch,workers,drain):
        accept(queue,batch)
        while job:=queue.claim(batch,'test-refine-inline'):
            r=execute(job['stage'],job['payload']);queue.update(job,state='complete',result=r)
        return queue.snapshot(batch)
    monkeypatch.setattr(flow,'model_call',fake);monkeypatch.setattr(worker,'run',inline)
    manifest=tmp_path/'jobs.json';cfg=tmp_path/'config.json';dest=tmp_path/'process'
    save_json(manifest,{'schema_version':'gemini-media-jobs.v1','jobs':[{'item':plan['item'],'deliverables':['transcript_refinement'],'expected_version':plan['version']}]})
    save_json(cfg,{'review_root':str(root),'media_root':str(root),'capacity_root':str(tmp_path/'capacity'),'max_calls':4,'budget_usd':1})
    first=process(store,manifest,cfg,dest,'a');rev=s.load(plan['item'])[1]['revision']
    second=process(store,manifest,cfg,dest,'a')
    assert first['batch']==second['batch'] and calls==['generate','review'] and s.load(plan['item'])[1]['revision']==rev
    with store.connection() as c:stages=[r['stage'] for r in c.execute('SELECT t.stage FROM media_ingest.tasks t JOIN media_ingest.batch_tasks bt ON bt.task=t.id WHERE bt.batch=%s',(first['batch'],))]
    assert set(stages)=={'transcript_refinement','delivery'}
    with store.connection() as c:
        registered=c.execute('SELECT source_sha FROM media_ingest.recordings WHERE item=%s',(plan['item'],)).fetchone()['source_sha']
    assert registered==plan['source_video_sha256']

def test_unknown_dispatch_is_saved_and_never_resent(setup,tmp_path,monkeypatch):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path);calls=[]
    class Unknown(flow.VisionReviewer):
        def generate(self,contents):calls.append(1);raise TimeoutError('outcome unknown')
    monkeypatch.setattr(flow,'VisionReviewer',Unknown)
    with pytest.raises(TimeoutError):flow.execute(plan,out,max_calls=2,budget_usd=1)
    with pytest.raises(ValueError,match='never resend'):flow.execute(plan,out,max_calls=2,budget_usd=1)
    assert calls==[1] and store.load(plan['item'])[1]['revision']==read_json(out/'source-context.json')['revision']

def test_argument_source_never_marks_source_hold_qualified(setup,tmp_path):
    from backend.pipeline.argument_source import build_argument_source_package
    store,root,out,plan,cert,pid=prepared(setup,tmp_path);rows,c=store.load(plan['item'])
    c['timing_quality']={'status':'qualified','paragraph_states':{pid:{'status':'qualified'}},'source_holds':{pid:{'reason':'transcript_content_ambiguity'}}}
    store.commit(plan['item'],'a','fixture-source-hold-only',{'operations':[]},rows,c,'fixture')
    p=next(p for p in build_argument_source_package(root,plan['item'])['paragraphs'] if p['paragraph_id']==pid)
    assert p['timing_status']=='withheld' and p['source_hold']['reason']=='transcript_content_ambiguity'

def test_repeated_filler_uncertainty_is_observation_but_negation_is_not():
    q={'old':'放','occurrence':1,'reason':'可能是口語重複，也可能是中斷起語'}
    assert flow.repeated_filler_observation('立約的雙方，放，立約的雙方站在同等地位。',q)
    assert not flow.repeated_filler_observation('立約的雙方，不，立約的雙方站在同等地位。',{**q,'old':'不'})
    assert not flow.repeated_filler_observation('立約的雙方，放，另一方站在同等地位。',q)


@pytest.mark.parametrize('version',['v1','v2','v3','v4','v5','v6'])
def test_versioned_proofs_keep_their_review_and_only_identical_generation_is_reused(setup,tmp_path,version):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path)
    r=copy.deepcopy(cert['records'][0])
    policy='slide-transcript-refinement.'+version
    review={'v1':flow.REVIEW_V1,'v2':flow.REVIEW_V2,'v3':flow.REVIEW_V3,'v4':flow.REVIEW_V4,'v5':flow.REVIEW_V5,'v6':flow.REVIEW_V6}[version]
    r['generation']['request'].update(policy=policy,prompt=(flow.POLICIES/f'slide_transcript_refinement_{version}.txt').read_text())
    r['generation']['request_sha256']=object_sha(r['generation']['request'])
    r['review']['request']['prompt']=review
    r['review']['request_sha256']=object_sha(r['review']['request'])
    assert flow.verify_case_record(r)[0]
    reuse=tmp_path/'saved';save_json(reuse/'cases'/(r['case']['id']+'.json'),r)
    allowed={flow.POLICY}
    if flow.POLICY=='slide-transcript-refinement.v6':allowed.add('slide-transcript-refinement.v5')
    assert bool(flow.reuse_generation(reuse,r['case']))==(policy in allowed)
    r['review']['request']['prompt']=flow.REVIEW_V4 if version!='v4' else flow.REVIEW_V1
    r['review']['request_sha256']=object_sha(r['review']['request'])
    with pytest.raises(ValueError,match='postimage'):flow.verify_case_record(r)


def test_generation_policy_label_cannot_relabel_old_prompt(setup,tmp_path):
    *_,cert,pid=prepared(setup,tmp_path)
    r=cert['records'][0];r['generation']['request']['policy']='slide-transcript-refinement.v1' if flow.POLICY!='slide-transcript-refinement.v1' else flow.CANDIDATE_POLICY
    r['generation']['request_sha256']=object_sha(r['generation']['request'])
    with pytest.raises(ValueError,match='policy'):flow.verify_case_record(r)


def test_eval_grades_the_actual_whole_paragraph_write_set():
    from backend.pipeline.slide_master_calibration import eligible_answer
    case={'id':'two-edits','target_paragraph':{'text':'甲乙'},'context_paragraphs':[],
          'events':[{'event_id':'e-1','image_sha256':'0'*64,'kind':'text',
                     'explanation_binding':{'paragraph_id':'1'}}]}
    r=record(case,'甲','丙')
    r['generation']['raw']['answer']['proposals'].append({'old':'乙','new':'丁','occurrence':1,'reason':'second edit','slide_event_ids':['e-1']})
    r['generation']['response_sha256']=object_sha(r['generation']['raw'])
    a=validate(r['generation']['raw']['answer'],case);after=postimage('甲乙',a['proposals'])
    payload={**packet(case),'candidate':a,'postimage':after,'postimage_sha256':hashlib.sha256(after.encode()).hexdigest()}
    r['review']['request']['payload']=payload;r['review']['request_sha256']=object_sha(r['review']['request'])
    r['review']['raw']['answer'].update(postimage_sha256=payload['postimage_sha256'])
    r['review']['raw']['answer']['edit_verdicts'].append({'id':'edit-2','decision':'reject','reason':'unspoken addition'})
    r['review']['response_sha256']=object_sha(r['review']['raw'])
    assert eligible_answer(r)=={'proposals':[],'issues':[]}


def test_review_only_version_reuses_exact_v5_proof_without_relabelling(setup,tmp_path):
    from backend.pipeline.slide_master_calibration import reused_generation
    *_,cert,pid=prepared(setup,tmp_path)
    r=copy.deepcopy(cert['records'][0]);r['policy']='slide-transcript-refinement.v6'
    r['generation']['request'].update(policy='slide-transcript-refinement.v5',prompt=(flow.POLICIES/'slide_transcript_refinement_v5.txt').read_text())
    r['generation']['request_sha256']=object_sha(r['generation']['request'])
    r['review']['request'].update(policy='slide-transcript-refinement.v6',prompt=flow.REVIEW_V6)
    r['review']['request_sha256']=object_sha(r['review']['request'])
    assert flow.verify_case_record(r)[0]
    save_json(tmp_path/'generations'/(r['case']['id']+'.json'),r['generation'])
    reused=reused_generation(tmp_path,r['case'])
    assert reused['request']==r['generation']['request'] and reused['raw']==r['generation']['raw']
    assert reused['request']['policy']=='slide-transcript-refinement.v5'
    changed=copy.deepcopy(r['case']);changed['target_paragraph']['text']+='changed'
    with pytest.raises(ValueError,match='exact unchanged'):reused_generation(tmp_path,changed)
    r['generation']['request'].update(policy='slide-transcript-refinement.v1',prompt=(flow.POLICIES/'slide_transcript_refinement_v1.txt').read_text())
    r['generation']['request_sha256']=object_sha(r['generation']['request'])
    with pytest.raises(ValueError,match='policy'):flow.verify_case_record(r)


def test_certificate_cannot_label_another_policy_as_current(setup,tmp_path):
    store,root,out,plan,cert,pid=prepared(setup,tmp_path)
    cert['policy']='slide-transcript-refinement.v1' if flow.POLICY!='slide-transcript-refinement.v1' else 'slide-transcript-refinement.v2'
    with pytest.raises(ValueError,match='certificate and record policy'):flow.apply(store,plan,cert,cert['operation_id'])


def test_corrupt_policy_type_is_a_validation_error(setup,tmp_path):
    *_,cert,pid=prepared(setup,tmp_path)
    r=cert['records'][0];r['policy']=7
    with pytest.raises(ValueError,match='Invalid generation policy'):flow.verify_case_record(r)
