import copy
import sys
from pathlib import Path
import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_slide_explanation_bindings import legacy_import
from backend.tests.test_original_slide_extraction import FakeVision
from backend.tests.test_media_batch import store
from backend.pipeline import slide_refresh as refresh,original_slide_extraction as extraction
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha
from backend.api.sc_api.transcript_review import ReviewError

ITEM='講道 test'
ACTOR='owner'

class Vision(FakeVision):
    def generate(self,contents):
        result=super().generate(contents);result['model']=self.model;return result


def fixture(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid=legacy_import(setup,tmp_path)
    c=copy.deepcopy(c);c['groups']=[g for g in c['groups'] if g['id']=='g-e-00'];c['occurrences']={'e-00':c['occurrences']['e-00']}
    s.commit(ITEM,'fixture','select-proven-event',{'operations':[]},rows,c,'fixture')
    rows,c=s.load(ITEM)
    # Match the authorized actor supplied by the existing real Editor fixture.
    actor=s.meta(ITEM)[1]['assigned_to']
    monkeypatch.setattr(extraction,'VisionReviewer',Vision);Vision.calls=[]
    return s,root,rows,c,pid,actor


def test_refresh_and_retry_preserve_spoken_layout_and_original_explanation(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch);out=tmp_path/'refresh'
    before=(root/'script_review'/f'{ITEM}.json').read_bytes()
    plan=refresh.prepare(root,ITEM,out,actor);r=refresh.execute(plan,out,max_calls=6,budget_usd=1)
    assert r['markdowns']==r['explanations']==1 and r['updated_events']==1 and r['pending']==0
    assert len(Vision.calls)==3
    after_rows,after=s.load(ITEM);assert after_rows==rows and after['groups']==c['groups'] and after['paragraph_bindings']==c['paragraph_bindings']
    assert (root/'script_review'/f'{ITEM}.json').read_bytes()==before
    assert after['occurrences']['e-00']['explanation_binding']['paragraph_id']==pid
    assert refresh.execute(plan,out,max_calls=6,budget_usd=1)==r and len(Vision.calls)==3
    new=refresh.prepare(root,ITEM,tmp_path/'next',actor)
    assert refresh.execute(new,tmp_path/'next',max_calls=6,budget_usd=1)['updated_events']==0
    assert len(Vision.calls)==3


@pytest.mark.parametrize('fault',['png','text','time','placement','metadata'])
def test_frozen_source_drift_never_calls_a_model_or_commits(setup,tmp_path,monkeypatch,fault):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch);out=tmp_path/'refresh';plan=refresh.prepare(root,ITEM,out,actor)
    if fault=='png':(root/c['visual_assets']['a1']['image']).write_bytes(b'drift')
    elif fault=='metadata':
        catalog=read_json(root/'config/sermon.json');next(m for m in catalog if m['item']==ITEM)['assigned_to']='another';save_json(root/'config/sermon.json',catalog)
    else:
        if fault=='text':rows[0]['text']+='drift'
        elif fault=='time':c['paragraph_bindings'][pid]['start_ms']+=1
        else:c['groups'][0]['hidden']=True
        s.commit(ITEM,'fixture','drift',{'operations':[]},rows,c,'fixture')
    version=(s.folder(ITEM)/'context.json').read_bytes()
    with pytest.raises((ValueError,ReviewError,PermissionError)):refresh.execute(plan,out,max_calls=6,budget_usd=1)
    assert not Vision.calls and (s.folder(ITEM)/'context.json').read_bytes()==version


def test_commit_survives_missing_outer_receipt_without_second_call_or_write(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch);out=tmp_path/'refresh';plan=refresh.prepare(root,ITEM,out,actor)
    r=refresh.execute(plan,out,max_calls=6,budget_usd=1);version=(s.folder(ITEM)/'context.json').read_bytes()
    (out/'slides-receipt.json').unlink()
    assert refresh.execute(plan,out,max_calls=6,budget_usd=1)==r
    assert len(Vision.calls)==3 and (s.folder(ITEM)/'context.json').read_bytes()==version


def test_unknown_is_never_resent(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch);out=tmp_path/'refresh';plan=refresh.prepare(root,ITEM,out,actor)
    class Unknown(Vision):
        def generate(self,contents):raise TimeoutError('unknown')
    monkeypatch.setattr(extraction,'VisionReviewer',Unknown)
    with pytest.raises(TimeoutError):refresh.execute(plan,out,max_calls=6,budget_usd=1)
    monkeypatch.setattr(extraction,'VisionReviewer',Vision)
    with pytest.raises(ValueError,match='never resend'):refresh.execute(plan,out,max_calls=6,budget_usd=1)
    assert not Vision.calls


def test_current_materials_can_be_verified_without_taking_another_editors_claim(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch);out=tmp_path/'refresh'
    refresh.execute(refresh.prepare(root,ITEM,out,actor),out,max_calls=6,budget_usd=1)
    catalog=read_json(root/'config/sermon.json');next(m for m in catalog if m['item']==ITEM)['assigned_to']='another';save_json(root/'config/sermon.json',catalog)
    Vision.calls=[];out=tmp_path/'current'
    result=refresh.execute(refresh.prepare(root,ITEM,out,actor),out,max_calls=6,budget_usd=1)
    assert result['updated_events']==0 and not Vision.calls


def test_missing_explanation_does_not_use_display_placement(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch)
    c['occurrences']['e-00']['explanation_binding']=None
    s.commit(ITEM,'fixture','clear-binding',{'operations':[]},rows,c,'fixture')
    with pytest.raises(ValueError,match='Missing committed explanation'):refresh.prepare(root,ITEM,tmp_path/'refresh',actor)


def saved_run(s,root,rows,c,pid,tmp):
    from PIL import Image
    import shutil
    run=tmp/'saved';part=run/'part-0000';ep=part/'evidence';ep.mkdir(parents=True)
    save_json(run/'script.json',rows);save_json(run/'context.json',c)
    asset=c['visual_assets']['a1'];first=ep/'old.png';shutil.copyfile(root/asset['image'],first)
    second=ep/'new.png';Image.new('RGB',(40,30),'blue').save(second)
    events=[];assets=[];bindings=[]
    for sid,aid,p in [('e-00','a1',first),('e-01','a2',second)]:
        occ={'event_id':sid,'asset_id':aid,'time_ms':235000,'capture_ms':235000,'kind':'new_slide'}
        events.append(occ);assets.append({'asset_id':aid,'image_sha256':file_sha(p),'original_image':p.name})
        bindings.append({**occ,'important':True,'aligned_paragraph_id':pid,'helps_reader_understand':'original saved model explanation'})
    save_json(ep/'slide_evidence.json',{'source_video_sha256':c['source_video_sha256'],'assets':assets,'occurrences':events})
    save_json(part/'alignment/editor_slide_bindings.json',{'slide_evidence_sha256':file_sha(ep/'slide_evidence.json'),'transcript_sha256':file_sha(run/'script.json'),'bindings':bindings})
    return run


def test_saved_run_recovers_omitted_event_with_existing_materials_offline(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch)
    run=saved_run(s,root,rows,c,pid,tmp_path);out=tmp_path/'refresh'
    plan=refresh.prepare(root,ITEM,out,actor,source_run=run)
    reuse=tmp_path/'reuse';extraction.extract_originals(plan['events'],reuse,source_video_sha256=c['source_video_sha256'])
    Vision.calls=[]
    # This is a separate, explicitly bound plan; the earlier planning output is not modified.
    out=tmp_path/'offline';plan=refresh.prepare(root,ITEM,out,actor,source_run=run,reuse_materials=reuse)
    r=refresh.execute(plan,out,max_calls=6,budget_usd=1,offline=True)
    assert r['event_count']==r['explanations']==2 and r['markdowns']==r['diagrams']==1
    assert not Vision.calls and s.load(ITEM)[0]==rows


def test_pending_content_is_delivered_only_to_editor_not_downstream(setup,tmp_path,monkeypatch):
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch)
    class Uncertain(Vision):
        def generate(self,contents):
            result=super().generate(contents)
            if self.schema is extraction.REVIEW:
                result['answer']['results'][0]['uncertainties']=[{'bbox':[0,0,100,100],'quote':'可見文字','reason':'unreadable important word','impact':'content'}]
            return result
    monkeypatch.setattr(extraction,'VisionReviewer',Uncertain);out=tmp_path/'refresh'
    r=refresh.execute(refresh.prepare(root,ITEM,out,actor),out,max_calls=6,budget_usd=1)
    assert r['status']=='pending_human' and r['pending']==1 and r['markdowns']==0
    packet=refresh.build_slide_material_package(root,ITEM)
    assert not packet['events'] and len(packet['pending_events'])==1
    assert 'markdown' not in packet['pending_events'][0] and 'png_asset' not in packet['pending_events'][0]


def test_normal_process_entry_and_retry_keep_batch_budget_and_saved_answers(store,setup,tmp_path,monkeypatch,capsys):
    from backend.pipeline.media_batch import worker
    from backend.pipeline.media_batch.__main__ import main
    from backend.pipeline.media_batch.gemini_plan import accept
    from backend.pipeline.media_batch.process import execute
    s,root,rows,c,pid,actor=fixture(setup,tmp_path,monkeypatch)
    def inline(queue,batch,workers,drain):
        accept(queue,batch)
        while job:=queue.claim(batch,'test-inline'):
            result=execute(job['stage'],job['payload']);queue.update(job,state='complete',result=result)
        return queue.snapshot(batch)
    monkeypatch.setattr(worker,'run',inline)
    manifest=tmp_path/'jobs.json';config=tmp_path/'config.json';out=tmp_path/'command'
    save_json(manifest,{'schema_version':'slide-refresh-jobs.v1','jobs':[{'item':ITEM}]})
    save_json(config,{'review_root':str(root),'media_root':str(root),'capacity_root':str(tmp_path/'capacity'),'max_calls':6,'budget_usd':1})
    monkeypatch.setenv('MEDIA_BATCH_DATABASE_URL',store.dsn)
    monkeypatch.setattr(sys,'argv',['media_batch','process','--manifest',str(manifest),'--config',str(config),'--out',str(out),'--actor',actor])
    main();first=read_json(out/'process.json');version=s.load(ITEM)[1]['revision'];calls=len(Vision.calls)
    main();assert read_json(out/'process.json')==first and s.load(ITEM)[1]['revision']==version and len(Vision.calls)==calls==3
    value=read_json(config);value['max_calls']=12;save_json(config,value)
    with pytest.raises(ValueError,match='input/config changed'):main()


def test_parallel_runtime_snapshot_directory_winner_is_reused(tmp_path,monkeypatch):
    import errno,io,tarfile
    from backend.pipeline.media_batch import runtime_snapshot as runtime
    repo=tmp_path/'repo';repo.mkdir();(repo/'.git').touch()
    archive=io.BytesIO()
    with tarfile.open(fileobj=archive,mode='w'):pass
    expected='a'*64;target=tmp_path/'artifacts/.runtime'/expected
    def output(args,**kwargs):
        if args[:2]==['git','archive']:return archive.getvalue()
        if args[:2]==['git','rev-parse']:return 'b'*40+'\n'
        return expected+'\n'
    monkeypatch.setattr(runtime.subprocess,'check_output',output)
    original=Path.rename
    def raced(path,dest):
        if path.name.startswith('.preparing-'):
            target.mkdir(exist_ok=True)
            raise OSError(errno.ENOTEMPTY,'a concurrent worker already installed this snapshot')
        return original(path,dest)
    monkeypatch.setattr(Path,'rename',raced)
    assert runtime.runtime_root({'pipeline':'gemini-transcript-v1','artifact_root':str(tmp_path/'artifacts'),'implementation':expected},repo)==target


def test_refresh_implementation_drift_requires_shared_recovery_receipt(tmp_path,monkeypatch):
    from backend.pipeline.media_batch import process,engineering_recovery,gemini_plan
    monkeypatch.setattr(gemini_plan,'implementation',lambda:'corrected')
    payload={'config':{'implementation':'original'},'out':str(tmp_path)}
    with pytest.raises(ValueError,match='implementation changed'):
        process.execute('delivery',payload)
    called=[]
    monkeypatch.setattr(engineering_recovery,'verify',lambda p,c:called.append((p,c)))
    save_json(tmp_path/'slides-receipt.json',{'verified':'same original job'})
    monkeypatch.setattr(refresh,'verify_delivery',lambda r:r)
    assert process.execute('delivery',payload)=={'verified':'same original job'}
    assert called==[(payload,'corrected')]
