import copy,json
import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_slide_explanation_bindings import legacy_import
from backend.api.sc_api.transcript_review import digest,ReviewError
from backend.pipeline import slide_binding_refresh as refresh,slide_editor_alignment as align
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha
from backend.pipeline.slide_material_source import build_slide_material_package

ITEM='講道 test'


def prepared(setup,tmp_path,monkeypatch):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    c=copy.deepcopy(c);c['groups']=[g for g in c['groups'] if g['id']=='g-e-00']
    c['occurrences']={'e-00':c['occurrences']['e-00']};c['source_metadata']={'item':ITEM}
    rows=copy.deepcopy(rows);next(r for r in rows if r['index']==pid)['text']+=' 人工校對'
    g=c['groups'][0];c['reviews']['g:'+g['id']]={'decision':'confirmed','actor':'a','sha256':digest(store.group_target(c,g))}
    store.commit(ITEM,'a','human-edited-fixture',{'operations':[]},rows,c,'edit')
    pub=root/'script_published'/f'{ITEM}.json';pub.parent.mkdir(exist_ok=True);pub.write_bytes(b'unchanged published source')
    calls=[]
    class Adapter:
        provider='openai';model='gpt-6.1-sol';config={}
        def contents(self,ids,paths):self.ids=ids;return [{'role':'user','content':[]}]
        def generate(self,*args):
            calls.append(self.ids)
            return {'model':self.model,'transport':'codex_subscription','answer':{'results':[
                {'event_id':sid,'category':'exegetical_evidence_text','important':True,
                 'aligned_paragraph_id':pid,'helps_reader_understand':'首段開始解說本圖','cross_channel_notes':''}
                for sid in self.ids]}}
        def text(self,raw):return json.dumps(raw['answer'])
        def usage(self,raw):return {'estimated_usd_upper':0}
    monkeypatch.setattr(align,'_prepare_adapter',lambda *a:Adapter())
    out=tmp_path/'refresh';plan=refresh.prepare(root,ITEM,out,'a')
    return store,root,out,plan,calls


def test_picture_confirmation_does_not_refresh_stale_explanation_but_source_revalidation_does(setup,tmp_path,monkeypatch):
    store,root,out,plan,calls=prepared(setup,tmp_path,monkeypatch)
    rows,before=store.load(ITEM);script=(root/'script_review'/f'{ITEM}.json').read_bytes()
    pub=(root/'script_published'/f'{ITEM}.json').read_bytes()
    assert plan['event_ids']==['e-00']
    assert store.slide_review_status(ITEM,rows,before)['g-e-00']['status']=='confirmed'
    assert build_slide_material_package(root,ITEM)['stats']['explanation_unbound_count']==1
    receipt=refresh.execute(plan,out,max_calls=1,budget_usd=1)
    after_rows,after=store.load(ITEM)
    assert after_rows==rows and after['groups']==before['groups'] and after['reviews']==before['reviews']
    assert after['visual_assets']==before['visual_assets'] and after['paragraph_bindings']==before['paragraph_bindings']
    assert (root/'script_review'/f'{ITEM}.json').read_bytes()==script
    assert (root/'script_published'/f'{ITEM}.json').read_bytes()==pub
    assert receipt['explanations']==1 and receipt['pending']==0
    assert refresh.execute(plan,out,max_calls=1,budget_usd=1)==receipt and len(calls)==1


@pytest.mark.parametrize('fault',['text','image','frozen_image'])
def test_source_drift_is_rejected_before_model_dispatch(setup,tmp_path,monkeypatch,fault):
    store,root,out,plan,calls=prepared(setup,tmp_path,monkeypatch)
    rows,c=store.load(ITEM)
    if fault=='text':
        rows[0]['text']+=' concurrent edit';store.commit(ITEM,'a','concurrent-edit-1',{'operations':[]},rows,c,'edit')
    elif fault=='image':
        (root/c['visual_assets']['a1']['image']).write_bytes(b'changed live image')
    else:
        Path=__import__('pathlib').Path
        Path(read_json(out/'evidence/slide_evidence.json')['assets'][0]['original_image']).write_bytes(b'changed frozen image')
    with pytest.raises((ValueError,ReviewError)):refresh.execute(plan,out,max_calls=1,budget_usd=1)
    assert not calls
    assert build_slide_material_package(root,ITEM)['stats']['explanation_unbound_count']==1 if fault=='text' else True


def test_explicit_local_maintenance_preserves_other_editors_assignment(setup,tmp_path):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    path=root/'config/sermon.json';catalog=read_json(path)
    next(m for m in catalog if m['item']==ITEM)['assigned_to']='b';save_json(path,catalog)
    authority={'schema_version':'slide-binding-maintenance-authority.v1','actor':'a',
        'operation':'explanation_bindings_only','owner_directive':'补好','ticket':886,
        'scope':[{'item':ITEM,'version':digest(store.document_value(rows,c)),'event_ids':['e-00']}]}
    with pytest.raises(PermissionError):refresh.prepare(root,ITEM,tmp_path/'ordinary','a',event_ids=['e-00'],multi_paragraph=True)
    plan=refresh.prepare(root,ITEM,tmp_path/'maintenance','a',event_ids=['e-00'],multi_paragraph=True,maintenance_authority=authority)
    assert plan['alignment_batch_size']==1 and plan['maintenance_authority']==authority
    assert store.meta(ITEM)[1]['assigned_to']=='b' and store.load(ITEM)==(rows,c)
    with pytest.raises((PermissionError,ValueError)):
        refresh.prepare(root,ITEM,tmp_path/'wrong-scope','a',event_ids=[],multi_paragraph=True,maintenance_authority=authority)
    bad={**authority,'actor':'reader'}
    with pytest.raises(PermissionError):
        refresh.prepare(root,ITEM,tmp_path/'reader','reader',event_ids=['e-00'],multi_paragraph=True,maintenance_authority=bad)


def test_maintenance_authority_cannot_be_reused_after_source_revision(setup,tmp_path):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    authority={'schema_version':'slide-binding-maintenance-authority.v1','actor':'a','operation':'explanation_bindings_only',
        'owner_directive':'补好','ticket':886,'scope':[{'item':ITEM,'version':digest(store.document_value(rows,c)),'event_ids':['e-00']}]}
    rows[0]['text']+=' corrected';store.commit(ITEM,'a','new-source-for-maintenance',{},rows,c,'edit')
    with pytest.raises(PermissionError):
        refresh.prepare(root,ITEM,tmp_path/'stale-authority','a',event_ids=['e-00'],multi_paragraph=True,maintenance_authority=authority)


def test_existing_event_semantic_refresh_keeps_non_displayed_build_edges(setup,tmp_path,monkeypatch):
    store,root,out,old_plan,calls=prepared(setup,tmp_path,monkeypatch)
    rows,before=store.load(ITEM)
    pid=str(next(p['index'] for p in rows if p.get('text')))
    class Adapter:
        provider='openai';model='gpt-6.1-sol';config={}
        def contents(self,ids,paths):self.ids=ids;return [{'role':'user','content':[]}]
        def generate(self,*args):
            calls.append(self.ids)
            return {'model':self.model,'transport':'codex_subscription','answer':{'results':[
                {'event_id':sid,'category':'redundant_build','important':False,
                 'explained_paragraphs':[{'paragraph_id':pid,'reason':'This build starts the argument explained here'}],
                 'alignment_uncertainties':[],'helps_reader_understand':'','cross_channel_notes':''}
                for sid in self.ids]}}
        def text(self,raw):return json.dumps(raw['answer'])
        def usage(self,raw):return {'estimated_usd_upper':0}
    monkeypatch.setattr(align,'_prepare_adapter',lambda *a:Adapter())
    out=tmp_path/'multi-refresh'
    plan=refresh.prepare(root,ITEM,out,'a',event_ids=['e-00'],multi_paragraph=True)
    receipt=refresh.execute(plan,out,max_calls=1,budget_usd=1)
    after_rows,after=store.load(ITEM)
    assert after_rows==rows and after['groups']==before['groups'] and after['reviews']==before['reviews']
    assert after['occurrences']['e-00']['explanation_binding']['bindings'][0]['paragraph_id']==pid
    assert receipt['pending']==0 and len(calls)==1


def test_missing_scripture_switch_recovery_reuses_original_answer_and_binds_new_input(setup,tmp_path,monkeypatch):
    from backend.pipeline import scripture_slide_references
    from backend.pipeline.media_batch import engineering_recovery,gemini_plan
    store,root,unused,unused_plan,calls=prepared(setup,tmp_path,monkeypatch)
    rows,c=store.load(ITEM);pid=str(next(p['index'] for p in rows if p.get('text')))
    repaired=False
    class Adapter:
        provider='openai';model='gpt-6.1-sol';config={}
        def contents(self,ids,paths):self.ids=ids;return [{'role':'user','content':[]}]
        def generate(self,*args):
            calls.append(self.ids)
            return {'model':self.model,'transport':'codex_subscription','answer':{'results':[
                {'event_id':sid,'category':'exegetical_evidence_text','important':True,
                 'explained_paragraphs':[{'paragraph_id':pid,'reason':'substantive explanation'}],
                 'alignment_uncertainties':[] if repaired else ['missing actual next switch'],
                 'helps_reader_understand':'explanation','cross_channel_notes':''} for sid in self.ids]}}
        def text(self,raw):return json.dumps(raw['answer'])
        def usage(self,raw):return {'estimated_usd_upper':0}
    monkeypatch.setattr(align,'_prepare_adapter',lambda *a:Adapter())
    out=tmp_path/'timeline';plan=refresh.prepare(root,ITEM,out,'a',event_ids=['e-00'],multi_paragraph=True)
    with pytest.raises(ValueError,match='unresolved'):refresh.execute(plan,out,max_calls=2,budget_usd=1)
    monkeypatch.setattr(scripture_slide_references,'catalog',lambda *a:{'references':[
        {'event_id':'scripture-omitted','time_ms':240000,'capture_ms':240000,'image_sha256':'f'*64}]})
    value=refresh.prepare_timeline_recovery(plan,out,['e-00'])
    archive=out/'alignment/editor_slide_bindings.before-input-recovery.json';original=archive.read_bytes()
    proof=out/'engineering-recovery.json'
    save_json(proof,{'failed_task':'original-task','proof':{'alignment-input-recovery.json':file_sha(out/'alignment-input-recovery.json')}})
    payload=tmp_path/'payload.json';save_json(payload,{'out':str(out)})
    monkeypatch.setenv('MEDIA_BATCH_CONTEXT',json.dumps({'payload_path':str(payload),'task':'original-task'}))
    monkeypatch.setattr(engineering_recovery,'verify',lambda *a:None)
    saved_call=align.saved_call
    def local_saved_call(*a,**kw):
        import os
        context=os.environ.pop('MEDIA_BATCH_CONTEXT')
        try:return saved_call(*a,**kw)
        finally:os.environ['MEDIA_BATCH_CONTEXT']=context
    monkeypatch.setattr(align,'saved_call',local_saved_call)
    repaired=True
    result=refresh.execute(plan,out,max_calls=2,budget_usd=1)
    assert result['pending']==0 and len(calls)==2 and archive.read_bytes()==original
    requests=[read_json(p) for p in (out/'alignment/calls').glob('*/request.json')]
    assert len(requests)==2
    assert sorted(len(r['context_items'][-1]['occurrence_timeline']) for r in requests)==[1,2]
    assert read_json(out/'refresh-plan.json')==plan
    assert value['timeline'][-1]['event_id']=='scripture-omitted'
