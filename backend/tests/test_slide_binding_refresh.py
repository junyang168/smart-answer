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
