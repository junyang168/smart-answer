"""Counterexamples for relation cardinality, immutable inputs and all consumers."""
import copy
import json
import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_slide_explanation_bindings import legacy_import
from backend.pipeline import slide_editor_alignment as align
from backend.pipeline.slide_change_pilot import read_json,save_json,file_sha
from backend.pipeline.slide_explanation_bindings import (
    make_explanation_binding,make_explanation_set,explanation_members,valid_explanation_binding,explanation_coverage)
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.pipeline import transcript_slide_refinement as refine
from backend.pipeline.source_projection import spoken_source_rows
from backend.api.sc_api.transcript_review import digest
from backend.pipeline.slide_binding_refresh import prepare,experiment

ITEM='講道 test'


def multi_import(setup,tmp_path):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    a=c['visual_assets']['a1'];o=c['occurrences']['e-00']
    visible=spoken_source_rows(rows)
    edges=[make_explanation_binding(ITEM,{'event_id':'e-00',**o},a,str(p['index']),p['text'],
        c['paragraph_bindings'][str(p['index'])],'此段實際講解圖中文字',
        {'basis':'model_alignment',**{k:'1'*64 for k in ('request_sha256','response_sha256','transcript_sha256','slide_evidence_sha256')}})
        for p in visible[:2]]
    assert len(edges)==2
    binding=make_explanation_set(edges,rows)
    ev=tmp_path/'evidence';data=read_json(ev/'bindings.json')
    data['bindings'][0]['explanation_binding']=binding
    save_json(ev/'multi.json',data)
    align.import_bindings_to_review(ev,ev/'multi.json',store.folder(ITEM))
    return store,root,rows,c,binding


def test_multisegment_import_export_editor_and_refinement_keep_both_edges(setup,tmp_path):
    store,root,rows,c,b=multi_import(setup,tmp_path)
    package=build_slide_material_package(root,ITEM)
    e=next(e for e in package['events'] if e['event_id']=='e-00')
    pids=[x['paragraph_id'] for x in b['bindings']]
    assert [x['paragraph_id'] for x in e['paragraph_bindings']]==pids
    assert e['explanation_coverage']=='multi_paragraph_evaluated'
    d=store.document('a',ITEM)
    assert d['slide_explanation_index']['e-00']==pids
    plan=refine.prepare(root,ITEM,tmp_path/'refinement','a',d['version'],mode='candidate_only')
    cases={str(r['target_paragraph']['index']):r for r in plan['cases']}
    for pid in pids:
        event=next(e for e in cases[pid]['events'] if e['event_id']=='e-00')
        assert event['explanation_binding']['paragraph_id']==pid
    assert store.load(ITEM)[0]==rows


def test_any_stale_edge_withholds_set_and_does_not_revoke_picture(setup,tmp_path):
    store,root,rows,c,b=multi_import(setup,tmp_path)
    rows,c=store.load(ITEM);pid=b['bindings'][1]['paragraph_id']
    before=store.slide_review_status(ITEM,rows,c)
    changed=copy.deepcopy(rows);next(p for p in changed if str(p['index'])==pid)['text']+=' new words'
    assert not valid_explanation_binding(b,ITEM,'e-00',c['occurrences']['e-00'],c['visual_assets']['a1'],
        {str(p['index']):p for p in spoken_source_rows(changed)},c['paragraph_bindings'])
    assert explanation_coverage(b,changed)=='coverage_stale'
    assert store.slide_review_status(ITEM,changed,c)==before


@pytest.mark.parametrize('fault',['duplicate','unknown','order','blank_reason','none'])
def test_multi_model_answer_rejects_invalid_edges_before_import(setup,tmp_path,monkeypatch,fault):
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    plan=prepare(root,ITEM,tmp_path/'trial','a',event_ids=['e-00'],multi_paragraph=True)
    pids=[str(p['index']) for p in spoken_source_rows(rows)][:2]
    chosen=pids if fault=='blank_reason' else [pids[0],pids[0]] if fault=='duplicate' else ['missing'] if fault=='unknown' else pids[::-1] if fault=='order' else []
    class Adapter:
        model='gpt-6.1-sol';provider='openai';config={}
        def contents(self,ids,paths):return [{'role':'user','content':[]}]
        def generate(self,contents):return {'results':[{'event_id':'e-00','category':'exegetical_evidence_text','important':True,
            'explained_paragraphs':[{'paragraph_id':p,'reason':'' if fault=='blank_reason' else 'real reason'} for p in chosen],
            'alignment_uncertainties':[],'helps_reader_understand':'說明','cross_channel_notes':''}]}
        def text(self,raw):return json.dumps(raw)
        def usage(self,raw):return {'estimated_usd_upper':0}
    monkeypatch.setattr(align,'_prepare_adapter',lambda *a:Adapter())
    with pytest.raises(ValueError):experiment(plan,tmp_path/'trial')
    assert store.load(ITEM)[0]==rows


@pytest.mark.parametrize('important',[True,False])
def test_noncontiguous_edges_and_one_paragraph_using_two_events(tmp_path,monkeypatch,important):
    from backend.tests.test_slide_editor_alignment import _write_fake_evidence
    ev=_write_fake_evidence(tmp_path);data=read_json(ev/'slide_evidence.json')
    data['occurrences'].append({**data['occurrences'][0],'event_id':'e-01','time_ms':245000})
    save_json(ev/'slide_evidence.json',data)
    script=tmp_path/'spoken.json'
    save_json(script,[{'index':i,'text':f'paragraph {i}','start_time':230+i,'end_time':231+i} for i in range(1,5)])
    class Adapter:
        model='gpt-6.1-sol';provider='openai';config={}
        def contents(self,ids,paths):return [{'role':'user','content':[]}]
        def generate(self,contents):return {'results':[{
            'event_id':sid,'category':'exegetical_evidence_text' if important else 'redundant_build','important':important,
            'explained_paragraphs':[{'paragraph_id':pid,'reason':'direct explanation'} for pid in pids],
            'alignment_uncertainties':[],'helps_reader_understand':'explanation' if important else '', 'cross_channel_notes':''}
            for sid,pids in [('e-00',['1','3']),('e-01',['2','3'])]]}
        def text(self,raw):return json.dumps(raw)
        def usage(self,raw):return {'estimated_usd_upper':0}
    monkeypatch.setattr(align,'_prepare_adapter',lambda *a:Adapter())
    result=align.align_and_filter_important_slides(ev,script,tmp_path/'aligned',provider='openai',multi_paragraph=True)
    edges=[[e['paragraph_id'] for e in explanation_members(b['explanation_binding'])] for b in result['bindings']]
    assert all(b['important']==important for b in result['bindings'])
    assert all(b['source_role']==('visual_source_candidate' if important else 'excluded') for b in result['bindings'])
    assert edges==[['1','3'],['2','3']]  # no interval-fill or same-image event conflation


def test_reviewed_renewals_accumulate_without_overwriting_other_edges(setup,tmp_path):
    from backend.pipeline.slide_explanation_bindings import renew_explanation
    store,root,rows,c,b=multi_import(setup,tmp_path)
    original=copy.deepcopy(b);first,second=b['bindings'];one=first['paragraph_id'];two=second['paragraph_id']
    renew=lambda old,new: {**old['provenance'],'basis':'reviewed_transcript_revision','certificate_sha256':'a'*64,
        'prior_binding_sha256':digest(old),'postimage_sha256':new['text_sha256']}
    result=renew_explanation(b,{two:'2'*64},renew)
    assert result['bindings'][0]==first
    result=renew_explanation(result,{one:'3'*64},renew)
    assert [e['text_sha256'] for e in result['bindings']]==['3'*64,'2'*64]
    assert b==original


def test_experiment_source_drift_rejected_before_dispatch(setup,tmp_path,monkeypatch):
    from backend.api.sc_api.transcript_review import ReviewError
    store,root,rows,c,pid=legacy_import(setup,tmp_path)
    out=tmp_path/'trial';plan=prepare(root,ITEM,out,'a',event_ids=['e-00'],multi_paragraph=True)
    changed=copy.deepcopy(rows);changed[0]['text']+=' concurrent edit'
    store.commit(ITEM,'a','multi-concurrent-edit',{'operations':[]},changed,c,'edit')
    def forbidden(*a,**k):raise AssertionError('must not dispatch stale experiment')
    monkeypatch.setattr(align,'_prepare_adapter',forbidden)
    with pytest.raises(ReviewError):experiment(plan,out)


def test_owner_approved_covenants_answer_keeps_analogies_and_excludes_next_slide():
    """Replay the actual saved answer, not a fabricated replacement or new model run."""
    from pathlib import Path
    repo=Path(__file__).resolve().parents[2]
    key=read_json(repo/'fixtures/slide_multiple_paragraph_covenants_key_v1.json')
    saved=read_json(Path(__file__).parent/'fixtures/slide_multiple_paragraph_covenants_answer.json')
    edges=explanation_members(saved['binding'])
    assert [e['paragraph_id'] for e in edges]==key['expected_paragraph_ids']
    assert not set(key['excluded_paragraph_ids']) & {e['paragraph_id'] for e in edges}
    assert all(e['provenance']['response_sha256']==key['saved_response_sha256'] for e in edges)
    assert valid_explanation_binding(saved['binding'],key['item'],key['event_id'],saved['occurrence'],
        {'image_sha256':key['image_sha256']},{str(p['index']):p for p in spoken_source_rows(saved['rows'])},saved['paragraph_bindings'])


def test_owner_key_blocks_missing_analogy_before_commit(tmp_path):
    from pathlib import Path
    from backend.pipeline.slide_binding_refresh import validate_evaluation_keys
    from backend.pipeline.slide_explanation_bindings import transcript_projection_sha
    saved=read_json(Path(__file__).parent/'fixtures/slide_multiple_paragraph_covenants_answer.json')
    save_json(tmp_path/'script.json',saved['rows'])
    key={'event_id':'c-0210','paragraph_ids':['233','234','235','236','237','238'],'match':'exact','owner_approved':True,
         'source_projection_sha256':transcript_projection_sha(saved['rows']),'image_sha256':saved['image_sha256']}
    plan={'item':ITEM,'maintenance_authority':{'scope':[{'item':ITEM,'evaluation_keys':[key]}]}}
    decisions={'bindings':[{'event_id':'c-0210','explanation_binding':saved['binding']}]}
    assert validate_evaluation_keys(plan,tmp_path,decisions)[0]['covered']==6
    incomplete=copy.deepcopy(decisions)
    incomplete['bindings'][0]['explanation_binding']['bindings']=[b for b in saved['binding']['bindings'] if b['paragraph_id'] not in ('235','236')]
    with pytest.raises(ValueError,match='regressed'):validate_evaluation_keys(plan,tmp_path,incomplete)
    assert read_json(tmp_path/'owner-key-evaluation.json')[0]['missing']==['235','236']
