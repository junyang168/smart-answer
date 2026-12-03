import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_scripture_slide_references import saved_run, ITEM
from backend.tests.test_original_slide_extraction import FakeVision
from backend.api.sc_api.transcript_review import read, atomic, ReviewError
from backend.pipeline import scripture_reference_materials as completion,original_slide_extraction as extraction
from backend.pipeline.scripture_slide_references import install,listing


class Vision(FakeVision):
    def generate(self,contents):return {**super().generate(contents),'model':self.model}


def prepared(setup,tmp_path,monkeypatch):
    store,root,doc,run=saved_run(setup,tmp_path)
    install(store,ITEM,run,'a')
    monkeypatch.setattr(extraction,'VisionReviewer',Vision);Vision.calls=[]
    out=tmp_path/'completion';plan=completion.prepare(root,ITEM,out,'a')
    return store,root,doc,out,plan


def test_completes_markdown_without_editing_manuscript_or_bindings(setup,tmp_path,monkeypatch):
    store,root,doc,out,plan=prepared(setup,tmp_path,monkeypatch)
    before=store.document('a',ITEM)
    result=completion.execute(plan,out,max_calls=3,budget_usd=1)
    assert result['markdowns']==1 and result['pending']==0
    refs=listing(store,ITEM,'a')['references']
    assert refs[0]['markdown']=='【黃】可見文字【/黃】 καὶ'
    assert refs[0]['markdown_status']=='reviewed'
    assert store.document('a',ITEM)==before
    assert completion.execute(plan,out,max_calls=3,budget_usd=1)==result
    assert len(Vision.calls)==3


def test_drift_is_rejected_before_new_call(setup,tmp_path,monkeypatch):
    store,root,doc,out,plan=prepared(setup,tmp_path,monkeypatch)
    path=store.folder(ITEM)/'scripture-reference-assets'/(plan['events'][0]['image_sha256']+'.png')
    path.write_bytes(b'changed')
    with pytest.raises(ValueError,match='PNG source drift'):completion.execute(plan,out)
    assert not Vision.calls


def test_tampered_markdown_is_not_served(setup,tmp_path,monkeypatch):
    store,root,doc,out,plan=prepared(setup,tmp_path,monkeypatch)
    completion.execute(plan,out,max_calls=3,budget_usd=1)
    path=store.folder(ITEM)/'scripture-reference-materials.json'
    value=read(path);value['materials']['e-00']['markdown']['verified']='tampered';atomic(path,value)
    with pytest.raises(ReviewError):listing(store,ITEM,'a')


def test_critical_uncertainty_is_not_exposed_as_reviewed_markdown(setup,tmp_path,monkeypatch):
    class Critical(Vision):
        def generate(self,contents):
            raw=super().generate(contents)
            if self.schema is extraction.REVIEW:
                raw['answer']['results'][0]['uncertainties']=[{'bbox':[0,0,500,500],
                    'quote':'可見文字','reason':'原圖關鍵文字不清','impact':'content'}]
            return raw
    store,root,doc,out,plan=prepared(setup,tmp_path,monkeypatch)
    monkeypatch.setattr(extraction,'VisionReviewer',Critical)
    result=completion.execute(plan,out,max_calls=3,budget_usd=1)
    assert result['markdowns']==0 and result['pending']==1
    ref=listing(store,ITEM,'a')['references'][0]
    assert ref['markdown'] is None and ref['markdown_status']=='pending_human'
