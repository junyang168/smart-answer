import copy
from pathlib import Path
import shutil
import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_slide_explanation_bindings import legacy_import
from backend.tests.test_original_slide_extraction import FakeVision
from backend.pipeline import original_slide_extraction as extraction
from backend.pipeline.slide_material_adoption import adopt_materials
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha
from backend.api.sc_api.transcript_review import digest,ReviewError


def prepared(setup,tmp_path,monkeypatch):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    c=copy.deepcopy(c);c['groups']=[g for g in c['groups'] if g['id']=='g-e-00']
    c['occurrences']={'e-00':c['occurrences']['e-00']}
    store.commit('講道 test','fixture','select-legacy-fixture',{'operations':[]},rows,c,'fixture')
    rows,c=store.load('講道 test');occ=c['occurrences']['e-00'];a=c['visual_assets'][occ['asset_id']]
    monkeypatch.setattr(extraction,'VisionReviewer',FakeVision)
    out=tmp_path/'delivery'
    result=extraction.extract_originals([{'event_id':'e-00','path':str(root/a['image']),
        'image_sha256':a['image_sha256'],'time_ms':occ['time_ms'],'capture_ms':occ['capture_ms'],'kind':'new_slide'}],
        out,source_video_sha256=c.get('source_video_sha256'))
    report=out/'evaluation.json'
    save_json(report,{'test_only':True,'semantic_result':'pass','argument_errors':0,'pending_human':[],
        'final_evidence_sha256':file_sha(out/'slide_evidence.json')})
    kwargs={'expected_version':digest(store.document_value(rows,c)),
        'evidence_sha256':file_sha(out/'slide_evidence.json'),'evaluation_path':report,'evaluation_sha256':file_sha(report)}
    return store,root,out,pid,kwargs


@pytest.mark.parametrize('layout',['same','external'])
def test_delivery_adopts_exact_color_markdown_and_preserves_spoken_publication_and_explanation(setup,tmp_path,monkeypatch,layout):
    store,root,out,pid,kwargs=prepared(setup,tmp_path,monkeypatch)
    script=root/'script_review/講道 test.json';before=script.read_bytes()
    published=root/'script_published/講道 test.json';published.parent.mkdir(exist_ok=True);published.write_bytes(b'published fixture')
    rows,c=store.load('講道 test');groups=copy.deepcopy(c['groups']);legacy=copy.deepcopy(c['visual_assets']['a1']['content'])
    evidence=out/'slide_evidence.json'
    if layout=='external':
        delivered=tmp_path/'delivered.json';shutil.copyfile(evidence,delivered);evidence=delivered;kwargs['asset_root']=out
    receipt=adopt_materials(root,'講道 test',evidence,**kwargs)
    assert script.read_bytes()==before and published.read_bytes()==b'published fixture'
    rows,after=store.load('講道 test');assert after['groups']==groups
    assert after['visual_assets']['a1']['content']==legacy
    event=next(e for e in build_slide_material_package(root,'講道 test')['events'] if e['event_id']=='e-00')
    assert '【黃】可見文字【/黃】' in event['markdown']['text']
    assert event['paragraph_bindings'][0]['paragraph_id']==pid
    assert event['review_status']['status']=='automatic'
    again=adopt_materials(root,'講道 test',evidence,**kwargs)
    assert again==receipt and store.load('講道 test')[1]['revision']==receipt['revision']


@pytest.mark.parametrize('defect',['version','image','event','pending','provenance','markdown'])
def test_delivery_rejects_drift_or_unqualified_material_without_writing(setup,tmp_path,monkeypatch,defect):
    store,root,out,pid,kwargs=prepared(setup,tmp_path,monkeypatch)
    rows,c=store.load('講道 test');context_path=store.folder('講道 test')/'context.json';before=context_path.read_bytes()
    if defect=='version':kwargs['expected_version']='0'*64
    elif defect=='image':(root/c['visual_assets']['a1']['image']).write_bytes(b'changed')
    else:
        data=read_json(out/'slide_evidence.json');m=data['assets'][0]['source_material']
        if defect=='event':data['occurrences'][0]['time_ms']+=1
        elif defect=='pending':m['human_review']={'status':'pending','questions':[]}
        elif defect=='provenance':m['provenance'].pop('review')
        else:m['markdown']['verified']+=' tampered'
        save_json(out/'slide_evidence.json',data)
        report=read_json(kwargs['evaluation_path']);report['final_evidence_sha256']=file_sha(out/'slide_evidence.json')
        save_json(kwargs['evaluation_path'],report)
        kwargs.update(evidence_sha256=file_sha(out/'slide_evidence.json'),evaluation_sha256=file_sha(kwargs['evaluation_path']))
    with pytest.raises((ValueError,ReviewError)):
        adopt_materials(root,'講道 test',out/'slide_evidence.json',**kwargs)
    assert context_path.read_bytes()==before
