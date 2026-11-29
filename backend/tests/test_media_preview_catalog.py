import json
from pathlib import Path
import pytest
from backend.pipeline.media_batch.preview_catalog import copy_legacy_snapshot
from backend.pipeline.media_batch.runtime import atomic


def test_snapshot_is_independent_preserves_private_edits_and_replays_without_overwrite(tmp_path):
    catalog=tmp_path/'catalog';review=tmp_path/'preview';catalog.mkdir();review.mkdir()
    atomic(review/'config/media_pipeline.json',{'catalog_root':str(catalog),'review_root':str(review)})
    atomic(catalog/'script/lecture.json',{'entries':[{'text':'original'}]})
    atomic(catalog/'script_review/lecture.json',[{'text':'catalog draft'}])
    atomic(review/'script_review/lecture.json',[{'text':'private manual edit'}])
    receipt=review/'snapshot.json';result=copy_legacy_snapshot(catalog,review,receipt)
    assert result['copied']==1 and result['protected_existing']==1 and result['model_calls']==0
    assert (review/'script/lecture.json').read_bytes()==(catalog/'script/lecture.json').read_bytes()
    assert not (review/'script/lecture.json').is_symlink()
    assert json.loads((review/'script_review/lecture.json').read_text())[0]['text']=='private manual edit'
    assert copy_legacy_snapshot(catalog,review,receipt)['copied']==0
    (review/'script/lecture.json').write_text('private change')
    assert json.loads((catalog/'script/lecture.json').read_text())['entries'][0]['text']=='original'


def test_snapshot_refuses_source_alias_or_write_through_directory(tmp_path):
    c=tmp_path/'catalog';r=tmp_path/'preview';c.mkdir();r.mkdir()
    atomic(c/'script/a.json',[])
    atomic(r/'config/media_pipeline.json',{'catalog_root':str(c),'review_root':str(r)})
    (r/'script').symlink_to(c/'script',target_is_directory=True)
    with pytest.raises(ValueError,match='symlinks'):copy_legacy_snapshot(c,r,r/'receipt.json')
    atomic(c/'config/media_pipeline.json',{'catalog_root':str(c),'review_root':str(c)})
    with pytest.raises(ValueError,match='isolated'):copy_legacy_snapshot(c,c,c/'receipt.json')


def test_legacy_editor_missing_artifacts_returns_404_without_server_paths():
    # Load the real endpoint without importing application startup/DB singletons.
    import ast
    from types import SimpleNamespace
    from typing import Optional
    from fastapi import APIRouter,FastAPI,Request,HTTPException
    from fastapi.testclient import TestClient
    source=Path(__file__).parents[1]/'api/sc_api/router.py'
    endpoint=next(n for n in ast.parse(source.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='get_sermon')
    def missing(*args):raise FileNotFoundError('/private/source/script/lecture.json')
    manager=SimpleNamespace(get_sermon_detail=missing);router=APIRouter()
    env={'router':router,'Request':Request,'Optional':Optional,'HTTPException':HTTPException,
         'review_reader':lambda user,item,request:user,'sermon_manager':manager}
    exec(compile(ast.Module(body=[endpoint],type_ignores=[]),str(source),'exec'),env)
    app=FastAPI();app.include_router(router);client=TestClient(app)
    r=client.get('/sermon/user/lecture/no_changes')
    assert r.status_code==404 and '/private/' not in r.text
    assert '尚未載入' in r.json()['detail']
    manager.get_sermon_detail=lambda *a:({'title':'lecture'},[{'text':'original'}],'sha')
    r=client.get('/sermon/user/lecture/no_changes')
    assert r.status_code==200 and r.json()['script']==[{'text':'original'}]


def test_native_editor_snapshot_preserves_committed_bundle_and_skips_live_intent(tmp_path):
    from backend.pipeline.media_batch.preview_catalog import copy_review_snapshot
    from backend.pipeline.media_batch.runtime import file_sha
    c=tmp_path/'catalog';r=tmp_path/'review';c.mkdir();r.mkdir()
    atomic(r/'config/media_pipeline.json',{'catalog_root':str(c),'review_root':str(r)})
    for item in ('ready','pending'):
        atomic(r/f'script_review/{item}.json',[{'text':'original'}])
        f=c/'transcript_review'/item
        atomic(f/'context.json',{'script_sha256':file_sha(r/f'script_review/{item}.json')})
        (f/'workflow.lock').touch();atomic(f/'revisions/0001.json',{'text':'history'})
    atomic(c/'transcript_review/pending/operations/write.prepared.json',{'files':[]})
    result=copy_review_snapshot(c,r,r/'native.json')
    assert result['copied']==1 and result['model_calls']==0
    assert not (r/'transcript_review/pending/context.json').exists()
    assert (r/'transcript_review/ready/revisions/0001.json').read_bytes()==(c/'transcript_review/ready/revisions/0001.json').read_bytes()
    atomic(r/'transcript_review/ready/context.json',{'manual':'private'})
    copy_review_snapshot(c,r,r/'again.json')
    assert json.loads((r/'transcript_review/ready/context.json').read_text())=={'manual':'private'}


def test_legacy_timeline_matches_string_and_numeric_ids_without_changing_source(tmp_path):
    from backend.api.sc_api.script_delta import ScriptDelta
    atomic(tmp_path/'script/item.json',{'entries':[
        {'index':1,'start':'00:00:00,000','end':'00:00:03,000'},
        {'index':2,'start':'00:00:03,000','end':'00:00:07,000'}]})
    rows=[{'index':'1','end_index':'2','text':'original'}]
    atomic(tmp_path/'script_review/item.json',rows)
    before=(tmp_path/'script_review/item.json').read_bytes()
    got,sha=ScriptDelta(str(tmp_path),'item').get_review_script_with_sha()
    assert got[0]['start_time']==0 and got[0]['end_time']==7 and got[0]['index']=='1'
    assert (tmp_path/'script_review/item.json').read_bytes()==before
    delta=ScriptDelta.__new__(ScriptDelta);delta.timelineDictionary={1:{},'1':{}}
    with pytest.raises(ValueError,match='Ambiguous'):delta._timeline_item('1')
