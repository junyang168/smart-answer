import copy,json
from pathlib import Path
from contextlib import contextmanager
import cv2,numpy as np,pytest
from backend.pipeline import editor_slide_runner as runner
from backend.pipeline.media_batch import layout_recovery as recovery
from backend.pipeline.slide_change_pilot import file_sha,save_json
from backend.tests.test_slide_visual_evidence import content


def test_layout_fallback_preserves_source_glyphs_but_never_waives_fidelity(tmp_path,monkeypatch):
    image=tmp_path/'source.png';frame=np.full((120,200,3),(90,25,8),np.uint8)
    cv2.putText(frame,'ABC',(12,50),cv2.FONT_HERSHEY_SIMPLEX,1,(250,250,250),2);cv2.imwrite(str(image),frame)
    c=content(False);c.update(background='#08195a',issues=[])
    c['text_regions']=[{'id':'r1','text':'ABC','bbox':[20,150,900,600],'color':'#ffffff','uncertain':False}]
    a={'content':c,'original_image':str(image),'image_sha256':file_sha(image),'image_width':200,'image_height':120,
       'svg':{'path':'original-reconstruction.svg'},'fidelity_review':{'status':'passed','issues':[]},'audit_severity':'none'}
    seen=[]
    def measure(svgs):
        seen.append(copy.deepcopy(svgs))
        return {aid:{'outside':[] if 'source-glyphs.v1' in svg else [{'id':'r1','y':1}], 'overlaps':[]} for aid,svg in svgs.items()}
    monkeypatch.setattr(runner,'measure',measure)
    before=copy.deepcopy(c);checks=runner.display_assets({'asset':a},tmp_path)
    assert checks['asset']=={'outside':[],'overlaps':[]}
    assert a['content']==before and a['display_note']=='source-glyphs.v1'
    assert 'ABC' in (tmp_path/'asset.svg').read_text()
    rejected=copy.deepcopy(a);rejected['fidelity_review']={'status':'failed','issues':['Wrong character']}
    rejected['audit_severity']='major';rejected.pop('display_note')
    assert runner.display_assets({'rejected':rejected},tmp_path)=={}
    assert not (tmp_path/'rejected.svg').exists()


def test_effective_hold_disclosure_requires_exact_layout_only_partition():
    rows=[{'event_id':'layout','reason':'layout: outside'},{'event_id':'text','reason':'fidelity: wrong word'}]
    result={'report_sha256':'source','held':rows}
    proof={'schema_version':'media-layout-display-recovery.v1','original_report_sha256':'source','added_event_ids':['layout'],'remaining_held':[rows[1]]}
    result['display_recovery']=proof
    assert recovery.effective_holds(result)==[rows[1]]
    for delta in [{'original_report_sha256':'other'},{'added_event_ids':['text'],'remaining_held':[rows[0]]},{'remaining_held':[]}]:
        assert recovery.effective_holds({**result,'display_recovery':{**proof,**delta}})==rows


@pytest.fixture
def prepared(tmp_path,monkeypatch):
    out=tmp_path/'out';run=out/'editor-slides';run.mkdir(parents=True)
    source=tmp_path/'source';source.write_bytes(b'original')
    save_json(run/'snapshot.json',{'source':file_sha(source)})
    save_json(run/'report.json',{'events':[]})
    proof=out/'engineering-recovery.json';save_json(proof,{'failed_task':'delivery','batch':'batch'})
    payload={'out':str(out),'info':{'source':str(source)},'item':'item','config':{'review_root':str(tmp_path/'review')}}
    held=[{'event_id':'one','reason':'layout: outside'}]
    h={'desired':'paused','config':{},'calls':0};t={'stage':'delivery','state':'failed','payload':payload,'recording':'recording'}
    slide={'id':'slides','state':'complete','result':{'held':held,'report_sha256':file_sha(run/'report.json'),'selected':0}}
    class Connection:
        def execute(self,query,args):
            self.row=h if 'batches WHERE' in query else slide if 'JOIN media_ingest.batch_tasks' in query else t
            return self
        def fetchone(self):return self.row
    class Store:
        @contextmanager
        def connection(self):yield Connection()
    monkeypatch.setattr(recovery,'verify',lambda *a:None);monkeypatch.setattr(recovery,'implementation',lambda:'fixed')
    monkeypatch.setattr(recovery,'ensure_storage',lambda *a:None)
    monkeypatch.setattr(runner,'collect',lambda *a:({}, {'one':{'asset_id':'asset'}},{'asset':{'fidelity_review':{'status':'failed'}}}))
    return Store(),source,run,slide


def test_display_recovery_refuses_source_drift_and_fidelity_rejection(prepared,monkeypatch):
    store,source,run,slide=prepared
    monkeypatch.setattr(runner,'display_assets',lambda *a:pytest.fail('rejected content must not render'))
    with pytest.raises(recovery.Conflict,match='Fidelity rejection'):recovery.apply(store,'batch','delivery')
    source.write_bytes(b'changed')
    with pytest.raises(recovery.Conflict,match='source/report changed'):recovery.apply(store,'batch','delivery')
    assert not (run.parent/'layout-display-recovery/intent.json').exists()


def test_display_recovery_does_not_overwrite_new_editor_version(prepared,monkeypatch):
    from backend.api.sc_api import transcript_review
    from backend.pipeline import slide_editor_alignment
    store,source,run,slide=prepared
    save_json(run/'editor_slide_bindings.json',{'bindings':[]});save_json(run/'slide_evidence.json',{'assets':[]})
    folder=run.parent/'review';op='import-slides-'+file_sha(run/'editor_slide_bindings.json')[:16]+'-'+file_sha(run/'slide_evidence.json')[:16]
    save_json(folder/'operations'/f'{op}.json',{'state':'committed','result':{'version':'old-version'}})
    class Review:
        def __init__(self,*a):pass
        def folder(self,*a):return folder
        @contextmanager
        def lock(self,*a):yield
        def load(self,*a):return [{'text':'human edit'}],{'paragraph_bindings':{}}
        def document_value(self,rows,ctx):return {'rows':rows,'context':ctx}
    monkeypatch.setattr(transcript_review,'ReviewStore',Review)
    monkeypatch.setattr(runner,'collect',lambda *a:({}, {'one':{'asset_id':'asset'}},{'asset':{'fidelity_review':{'status':'passed'},'display_note':'source-glyphs.v1'}}))
    monkeypatch.setattr(runner,'display_assets',lambda *a:{'asset':{'outside':[],'overlaps':[]}})
    monkeypatch.setattr(slide_editor_alignment,'import_bindings_to_review',lambda *a,**k:pytest.fail('human edit must survive'))
    with pytest.raises(recovery.Conflict,match='Editor changed'):recovery.apply(store,'batch','delivery')
    assert not (run.parent/'layout-display-recovery/intent.json').exists()
