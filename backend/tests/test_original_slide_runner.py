import pytest

from backend.pipeline.original_slide_runner import assemble
from backend.pipeline.original_slide_extraction import POLICY
from backend.pipeline.slide_change_pilot import file_sha, read_json, save_json


def fixture(tmp_path):
    run = tmp_path / 'run'
    out = tmp_path / 'out'
    part = run / 'part-0000'
    image = part / 'evidence/original.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(b'exact saved PNG bytes')
    save_json(out / 'script.json', [{'index':'p1','text':'原文'}])
    save_json(out / 'context.json', {'paragraph_bindings': {'p1': {'start_ms': 0}}})
    save_json(part / 'evidence/slide_evidence.json', {
        'source_video_sha256': 'source', 'policy': POLICY,
        'assets': [{'asset_id': 'a1', 'original_image': 'original.png',
                    'image_sha256': file_sha(image), 'source_material': {'human_review': None}}],
        'occurrences': [{'event_id': 'e1', 'asset_id': 'a1', 'time_ms': 10, 'capture_ms': 20}],
    })
    save_json(part / 'alignment/editor_slide_bindings.json', {
        'slide_evidence_sha256': file_sha(part / 'evidence/slide_evidence.json'),
        'transcript_sha256': file_sha(out / 'script.json'),
        'context_sha256': file_sha(out / 'context.json'),
        'bindings': [{'event_id': 'e1', 'asset_id': 'a1', 'important': True,
                      'category': 'important', 'aligned_paragraph_id': 'p1',
                      'helps_reader_understand': 'Explains the recorded argument'}],
    })
    return run, out, part


def test_replay_rejects_timeline_drift_even_when_transcript_text_is_unchanged(tmp_path):
    run, out, part = fixture(tmp_path)
    assert assemble(run, {'source': 'source'}, out) == 1
    explanation=read_json(out/'editor_slide_bindings.json')['bindings'][0]['explanation_binding']
    assert explanation['paragraph_id']=='p1' and explanation['provenance']['basis']=='saved_model_alignment'
    save_json(out / 'context.json', {'paragraph_bindings': {'p1': {'start_ms': 9000}}})
    with pytest.raises(ValueError, match='context or timeline changed'):
        assemble(run, {'source': 'source'}, out)


def test_important_page_without_placement_explanation_is_held(tmp_path):
    run, out, part = fixture(tmp_path)
    path = part / 'alignment/editor_slide_bindings.json'
    decisions = read_json(path)
    decisions['bindings'][0]['helps_reader_understand'] = ''
    save_json(path, decisions)
    assert assemble(run, {'source': 'source'}, out) == 0
    assert read_json(out / 'report.json')['events'][0]['reason'] == 'missing placement'


def test_video_orchestration_explicitly_uses_sol_for_change_detection_and_alignment(tmp_path,monkeypatch):
    from backend.pipeline import original_slide_runner as runner
    calls=[]
    monkeypatch.setattr(runner.subprocess,'check_output',lambda *a,**k:'1')
    monkeypatch.setattr(runner,'sample_and_detect',lambda *a,**k:None)
    def classify(out,*,provider):
        calls.append(('changes',provider))
        return {'events':[{'id':'e1','slide_image':'original.png','slide_sha256':'1'*64,
                           'time_ms':0,'capture_ms':0,'kind':'new_slide'}]}
    monkeypatch.setattr(runner,'classify_slides',classify)
    monkeypatch.setattr(runner,'extract_originals',lambda *a,**k:{
        'assets':[{'asset_id':'a1','original_image':'original.png'}],
        'occurrences':[{'event_id':'e1','asset_id':'a1'}]})
    output=tmp_path/'output'
    save_json(output/'script.json',[])
    save_json(output/'context.json',{})
    def align(evidence,script,folder,**kwargs):
        calls.append(('alignment',kwargs['provider']))
        save_json(folder/'editor_slide_bindings.json',{
            'slide_evidence_sha256':file_sha(evidence/'slide_evidence.json'),
            'transcript_sha256':file_sha(script),'context_sha256':file_sha(kwargs['context_path']),
            'bindings':[]})
    monkeypatch.setattr(runner.alignment,'align_and_filter_important_slides',align)
    runner.produce(tmp_path/'video.mp4',tmp_path/'output','source')
    assert calls==[('changes','openai'),('alignment','openai')]


def test_unbound_repair_keeps_accepted_answers_and_initial_verdicts(tmp_path,monkeypatch):
    from backend.pipeline import original_slide_runner as runner
    run,out,part=fixture(tmp_path)
    path=part/'alignment/editor_slide_bindings.json'
    prior=read_json(path)
    accepted=prior['bindings'][0].copy()
    prior['bindings'].append({**accepted,'event_id':'e2','aligned_paragraph_id':None})
    save_json(path,prior)
    calls=[]
    def repair(evidence,script,folder,**kwargs):
        calls.append(kwargs)
        result={**prior,'prompt_version':'repair',
                'bindings':[{**prior['bindings'][1],'important':False,'helps_reader_understand':''}]}
        save_json(path,result)
        return result
    monkeypatch.setattr(runner.alignment,'align_and_filter_important_slides',repair)
    timeline=[{'event_id':'e1','time_ms':0},{'event_id':'e2','time_ms':100}]
    fixed=runner.align_part(part,out,timeline)
    assert fixed['bindings'][0]==accepted
    assert fixed['bindings'][1]['important'] is False
    assert read_json(part/'alignment/initial_editor_slide_bindings.json')==prior
    assert calls[0]['event_ids']==['e2'] and calls[0]['batch_size']==1
    assert calls[0]['occurrence_timeline']==timeline
    assert runner.align_part(part,out,timeline)==fixed and len(calls)==1


def test_unbound_repair_does_not_hide_an_unresolved_call(tmp_path,monkeypatch):
    from backend.pipeline import original_slide_runner as runner
    run,out,part=fixture(tmp_path)
    path=part/'alignment/editor_slide_bindings.json';prior=read_json(path)
    prior['bindings'][0]['aligned_paragraph_id']=None;save_json(path,prior)
    def unknown(*args,**kwargs):raise ValueError('unknown dispatch: never resend')
    monkeypatch.setattr(runner.alignment,'align_and_filter_important_slides',unknown)
    with pytest.raises(ValueError,match='unknown dispatch'):runner.align_part(part,out,[])
    assert read_json(path)==prior
    assert not (part/'alignment/unbound_repair.json').exists()


def test_legacy_complete_context_qualification_is_once_and_preserves_parent(tmp_path,monkeypatch):
    from backend.pipeline import original_slide_runner as runner
    run,out,part=fixture(tmp_path);path=part/'alignment/editor_slide_bindings.json'
    prior=read_json(path);calls=[]
    def qualify(evidence,script,folder,**kwargs):
        calls.append(kwargs)
        result={**prior,'prompt_version':runner.alignment.UNBOUND_ALIGNMENT_PROMPT_VERSION}
        save_json(path,result)
        return result
    monkeypatch.setattr(runner.alignment,'align_and_filter_important_slides',qualify)
    fixed=runner.align_part(part,out,[],qualify_legacy=True)
    assert read_json(part/'alignment/before_complete_context_alignment.json')==prior
    intent=read_json(part/'alignment/complete_context_alignment.request.json')
    assert intent['normal_budget_usd']==2 and intent['engineering_additional_calls']==1
    assert calls[0]['event_ids']==['e1']
    assert runner.align_part(part,out,[],qualify_legacy=True)==fixed and len(calls)==1
    save_json(out/'context.json',{'changed':'source drift'})
    with pytest.raises(ValueError,match='source drift'):
        runner.align_part(part,out,[],qualify_legacy=True)
