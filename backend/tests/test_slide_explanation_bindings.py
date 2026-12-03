import copy
import pytest
from backend.tests.test_transcript_review import setup,adopted,confirmed
from backend.tests.test_original_slide_extraction import FakeVision,events
from backend.tests.test_slide_editor_alignment import _write_fake_evidence
from backend.pipeline import original_slide_extraction as extraction
from backend.pipeline.slide_editor_alignment import import_bindings_to_review
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.pipeline.slide_explanation_bindings import make_explanation_binding,resolve_explanation_bindings
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.source_projection import spoken_source_rows
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha


def legacy_import(setup,tmp_path):
    store,root,_=setup;adopted(setup);doc=confirmed(store);item='講道 test'
    ev=_write_fake_evidence(tmp_path);data=read_json(ev/'slide_evidence.json')
    a=data['assets'][0];a['image_sha256']=file_sha(ev/a['original_image'])
    a['fidelity_review']={'status':'passed','issues':[],'repaired':False}
    save_json(ev/'slide_evidence.json',data)
    pid=doc['script'][0]['index']
    save_json(ev/'bindings.json',{'bindings':[{'event_id':'e-00','asset_id':'a1','time_ms':235000,
        'aligned_paragraph_id':pid,'important':True,'helps_reader_understand':'原圖的結構對應這一段口述'}]})
    import_bindings_to_review(ev,ev/'bindings.json',store.folder(item))
    rows,context=store.load(item)
    return store,root,rows,context,pid


def test_committed_original_alignment_is_recovered_separately_from_current_placement(setup,tmp_path):
    store,root,rows,context,pid=legacy_import(setup,tmp_path);item='講道 test'
    packet=build_slide_material_package(root,item)
    event=next(e for e in packet['events'] if e['event_id']=='e-00')
    assert event['paragraph_bindings'][0]['paragraph_id']==pid
    assert event['paragraph_bindings'][0]['provenance']['basis']=='committed_legacy_alignment_import'
    moved=copy.deepcopy(context)
    next(g for g in moved['groups'] if g['id']=='g-e-00')['before_paragraph_id']=rows[1]['index']
    restored=resolve_explanation_bindings(item,rows,moved,committed_slide_imports(store,item))
    assert restored['e-00']['paragraph_id']==pid


@pytest.mark.parametrize('drift',['text','time','image','event_time'])
def test_recovery_rejects_current_source_drift(setup,tmp_path,drift):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    rows=copy.deepcopy(rows);c=copy.deepcopy(c)
    if drift=='text':next(r for r in rows if r['index']==pid)['text']+='新增內容'
    elif drift=='time':c['paragraph_bindings'][pid]['start_ms']+=1
    elif drift=='image':c['visual_assets']['a1']['image_sha256']='0'*64
    else:c['occurrences']['e-00']['time_ms']+=1
    assert 'e-00' not in resolve_explanation_bindings('講道 test',rows,c,committed_slide_imports(store,'講道 test'))


def test_tampered_import_receipt_does_not_establish_explanation(setup,tmp_path):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    for path in (store.folder('講道 test')/'operations').glob('import-slides-*.json'):
        op=read_json(path);op['result']['revision_sha256']='0'*64;save_json(path,op)
    assert 'e-00' not in resolve_explanation_bindings('講道 test',rows,c,committed_slide_imports(store,'講道 test'))


@pytest.mark.parametrize('mode',['placement','aligned','stale'])
def test_native_import_preserves_explicit_explanation_but_never_promotes_placement(setup,tmp_path,monkeypatch,mode):
    explicit=mode!='placement'
    store,root,_=setup;adopted(setup);doc=confirmed(store);item='講道 test'
    monkeypatch.setattr(extraction,'VisionReviewer',FakeVision)
    out=tmp_path/'native';data=extraction.extract_originals(events(tmp_path),out,source_video_sha256=doc['context']['source_video_sha256'])
    a=data['assets'][0];occ=data['occurrences'][0];pid=doc['script'][0]['index']
    paragraph=next(p for p in spoken_source_rows(doc['script']) if p['index']==pid)
    b={**occ,'important':True,'aligned_paragraph_id':pid,'helps_reader_understand':'講解內容',
        'alignment_provenance':{'paragraph_id':pid}}  # A bare presence flag is insufficient.
    if explicit:
        b['explanation_binding']=make_explanation_binding(item,occ,a,pid,paragraph['text'],
            doc['context']['paragraph_bindings'][pid],b['helps_reader_understand'],
            {'basis':'model_alignment',**{k:'1'*64 for k in ['request_sha256','response_sha256','transcript_sha256','slide_evidence_sha256']}})
    if mode=='stale':b['explanation_binding']['text_sha256']='0'*64
    save_json(out/'bindings.json',{'bindings':[b]})
    if mode=='stale':
        with pytest.raises(ValueError,match='explanation binding'):
            import_bindings_to_review(out,out/'bindings.json',store.folder(item))
        assert store.document('a',item)['version']==doc['version']
        assert not (store.folder(item)/'assets'/a['asset_id']).exists()
        return
    import_bindings_to_review(out,out/'bindings.json',store.folder(item))
    e=next(e for e in build_slide_material_package(root,item)['events'] if e['event_id']==occ['event_id'])
    assert e['layout_anchor']['paragraph_id']==pid
    assert bool(e['paragraph_bindings'])==explicit
    assert e['explanation_status']==('aligned_candidate' if explicit else 'unbound')
    if explicit:
        rows,c=store.load(item)
        c['occurrences'][occ['event_id']]['explanation_binding']['reason']='未經匯入的新解釋'
        assert occ['event_id'] not in resolve_explanation_bindings(item,rows,c,committed_slide_imports(store,item))


def test_oral_edit_retains_unchanged_image_review_but_invalidates_explanation(setup,tmp_path):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    assert store.slide_review_status('講道 test',rows,c)['g-e-00']['status']=='automatic'
    changed=copy.deepcopy(rows);next(r for r in changed if r['index']==pid)['text']+=' 校對後的新文字'
    timing=copy.deepcopy(c);timing['paragraph_bindings'][pid]['start_ms']+=1
    assert store.slide_review_status('講道 test',changed,timing)['g-e-00']['status']=='automatic'
    assert 'e-00' not in resolve_explanation_bindings('講道 test',changed,timing,committed_slide_imports(store,'講道 test'))
    moved=copy.deepcopy(timing);next(g for g in moved['groups'] if g['id']=='g-e-00')['before_paragraph_id']=rows[1]['index']
    assert store.slide_review_status('講道 test',changed,moved)['g-e-00']['status']=='requires_review'
