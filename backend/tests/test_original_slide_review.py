import json
import hashlib
from pathlib import Path
import pytest
from backend.tests.test_transcript_review import setup,adopted,confirmed,op
from backend.tests.test_original_slide_extraction import FakeVision,events
from backend.pipeline import original_slide_extraction as extraction
from backend.pipeline.slide_editor_alignment import import_bindings_to_review
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.pipeline.slide_change_pilot import save_json


def test_original_import_publish_and_source_export_keep_legacy_reviews(setup,tmp_path,monkeypatch):
    store,root,source=setup;item='講道 test'
    adopted(setup);doc=confirmed(store)
    monkeypatch.setattr(extraction,'VisionReviewer',FakeVision);FakeVision.calls=[]
    event_rows=events(tmp_path)
    out=tmp_path/'material'
    evidence=extraction.extract_originals(event_rows,out,source_video_sha256=doc['context']['source_video_sha256'])
    bindings=[{'event_id':occ['event_id'],'asset_id':occ['asset_id'],'time_ms':occ['time_ms'],
        'capture_ms':occ['capture_ms'],'category':'exegetical_evidence_text','important':True,
        'aligned_paragraph_id':doc['script'][n]['index'],'helps_reader_understand':'visible original',
        'alignment_provenance':{'paragraph_id':doc['script'][n]['index'],'transcript_sha256':doc['context']['script_sha256']}}
        for n,occ in enumerate(evidence['occurrences'])]
    save_json(out/'editor_slide_bindings.json',{'bindings':bindings})
    before=doc['script'];before_reviews=doc['context']['reviews']
    receipt=import_bindings_to_review(out,out/'editor_slide_bindings.json',store.folder(item),expected_version=doc['version'])
    current=store.document('a',item)
    assert current['script']==before
    assert current['context']['reviews']==before_reviews
    assert len(FakeVision.calls)==3
    for binding in bindings:
        gid='g-'+binding['event_id'];aid=binding['asset_id']
        assert current['slide_review_status'][gid]['status']=='automatic'
        assert not current['context']['visual_assets'][aid].get('svg_path')
        assert 'g:'+gid not in current['context']['reviews']
    # Existing operation receipt is replayable without calls, files or history writes.
    second=import_bindings_to_review(out,out/'editor_slide_bindings.json',store.folder(item),expected_version=doc['version'])
    assert second==receipt and len(FakeVision.calls)==3
    package=build_slide_material_package(root,item)
    originals=[e for e in package['events'] if e['kind']!='legacy']
    assert len(originals)==2 and {e['input_form'] for e in originals}=={'reviewed_markdown','original_png'}
    assert all(e['png_asset']['sha256']==e['image_sha256'] and not e['human_review'] for e in originals)
    assert all('api/sc_api/' in e['png_asset']['href'] for e in originals)
    assert str(root) not in json.dumps(package,ensure_ascii=False)
    store.publish('a',item,op(current))
    published=json.loads((root/'script_published'/f'{item}.json').read_text())
    assert '原始投影片（非口述）' in published['script'][0]['text']
    assert '可見文字' in published['script'][0]['text']
    # A source change invalidates the bound automatic result.
    a=current['context']['visual_assets'][bindings[0]['asset_id']]
    (root/a['image']).write_bytes(b'changed')
    changed=store.document('a',item)
    assert changed['slide_review_status']['g-'+bindings[0]['event_id']]['status']=='requires_review'
    from backend.api.sc_api.transcript_review import ReviewError
    from backend.pipeline.slide_change_pilot import object_sha
    with pytest.raises(ReviewError,match='原圖版本已改變'):
        store.mutate('a',item,op(changed,operations=[{'kind':'resolve_slide_material','id':bindings[0]['asset_id'],
            'decision':'use_original_png','material_sha256':object_sha(a['source_material'])}]))


def test_critical_text_is_withheld_until_source_bound_human_adjudication(setup,tmp_path,monkeypatch):
    from backend.api.sc_api.transcript_review import ReviewError
    from backend.pipeline.slide_change_pilot import object_sha
    class Critical(FakeVision):
        def generate(self,contents):
            raw=super().generate(contents)
            if self.schema is extraction.REVIEW:
                raw['answer']['results'][0]['uncertainties']=[{'bbox':[0,0,500,500],
                    'quote':'可見文字','reason':'關鍵字無法確定','impact':'content'}]
            return raw
    store,root,_=setup;item='講道 test';adopted(setup);doc=confirmed(store)
    monkeypatch.setattr(extraction,'VisionReviewer',Critical)
    out=tmp_path/'critical';rows=events(tmp_path)
    # Repeated appearances of the same ambiguous PNG preserve distinct event identities.
    rows.append({**rows[0],'event_id':'repeat','time_ms':50000})
    ev=extraction.extract_originals(rows,out,source_video_sha256=doc['context']['source_video_sha256'])
    bindings=[{'event_id':o['event_id'],'asset_id':o['asset_id'],'time_ms':o['time_ms'],'capture_ms':o['capture_ms'],
        'category':'exegetical_evidence_text','important':True,'aligned_paragraph_id':doc['script'][n%2]['index'],
        'helps_reader_understand':'source'} for n,o in enumerate(ev['occurrences'])]
    save_json(out/'editor_slide_bindings.json',{'bindings':bindings})
    import_bindings_to_review(out,out/'editor_slide_bindings.json',store.folder(item),expected_version=doc['version'])
    current=store.document('a',item);gid='g-'+bindings[0]['event_id'];aid=bindings[0]['asset_id']
    original=current['context']['visual_assets'][aid]['source_material']
    assert original['human_review']['status']=='pending'
    assert current['slide_review_status'][gid]['status']=='requires_review'
    package=build_slide_material_package(root,item)
    assert len(package['pending_events'])==2
    assert not any(e['asset_id']==aid for e in package['events'])
    assert all('png_asset' not in e and 'markdown' not in e and 'uncertainties' not in e for e in package['pending_events'])
    with pytest.raises(ReviewError,match='人工裁決'):
        store.mutate('a',item,op(current,operations=[{'kind':'group_review','id':gid,'decision':'confirmed',
            'content_sha256':current['group_shas'][gid]}]))
    with pytest.raises(ReviewError,match='投影片未確認'):
        store.publish('a',item,op(current))
    with pytest.raises(ReviewError,match='版本已改變'):
        store.mutate('a',item,op(current,operations=[{'kind':'resolve_slide_material','id':aid,
            'decision':'confirm_markdown','material_sha256':'old','markdown':'正確文字'}]))
    result=store.mutate('a',item,op(current,operations=[{'kind':'resolve_slide_material','id':aid,
        'decision':'confirm_markdown','material_sha256':object_sha(original),'markdown':'【黃】人工裁決文字【/黃】'}]))
    assert result['visual_assets'][aid]['source_material']==original
    resolved=store.document('a',item)
    assert resolved['group_shas'][gid]!=current['group_shas'][gid]
    assert resolved['slide_review_status'][gid]['status']=='confirmed'
    package=build_slide_material_package(root,item)
    assert not package['pending_events']
    admitted=[e for e in package['events'] if e['asset_id']==aid]
    assert len(admitted)==2 and {e['markdown']['text'] for e in admitted}=={'【黃】人工裁決文字【/黃】'}
    assert all('draft' not in e['markdown'] and 'reviewed' not in e['markdown'] for e in admitted)
    store.publish('a',item,op(resolved))


def test_authenticated_slide_source_endpoint_keeps_native_editor_version(setup,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from urllib.parse import quote
    from backend.tests.test_transcript_review import signed
    from backend.api.sc_api.transcript_review_router import create_review_router
    store,root,_=setup;item='講道 test';adopted(setup);confirmed(store)
    monkeypatch.setenv('TRANSCRIPT_REVIEW_ACTION_SECRET','test-secret')
    app=FastAPI();app.include_router(create_review_router(root),prefix='/sc_api');client=TestClient(app)
    path='/sc_api/slide_sources/'+quote(item,safe='')
    assert client.get(path).status_code==401
    response=client.get(path,headers=signed('GET',path))
    assert response.status_code==200
    assert response.headers['cache-control']=='private, no-store'
    package=response.json()
    assert package['editor_version']==store.document('a',item)['version']
    assert package['events'] and not package['pending_events']
    assert 'svg_xml' not in json.dumps(package)
