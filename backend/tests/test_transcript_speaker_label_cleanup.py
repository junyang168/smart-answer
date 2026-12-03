import copy
import pytest
from backend.tests.test_transcript_review import setup
from backend.tests.test_slide_explanation_bindings import legacy_import
from backend.pipeline import transcript_speaker_label_cleanup as cleanup
from backend.pipeline.slide_editor_alignment import import_bindings_to_review
from backend.pipeline.slide_material_source import build_slide_material_package
from backend.api.sc_api.transcript_review import digest, read, ReviewError
from backend.pipeline.slide_change_pilot import save_json


def source(texts=('原來。', '繼續。')):
    return {'text': '\n\n'.join('**教授**：' + t for t in texts),
            'speaker_turns': [{'speaker': f'w{i}:spk:0', 'role': 'professor', 'text': t}
                              for i, t in enumerate(texts)]}


def test_cleanup_removes_only_generated_prefixes_and_keeps_all_editor_changes():
    s = source()
    edited = '**教授**：原來~~啊~~。\n\n**教授**：繼續改過的字。'
    assert cleanup.clean_text(edited, s) == '原來~~啊~~。\n\n繼續改過的字。'
    # A quoted label inside the lecturer's speech is not owned by the renderer.
    assert cleanup.clean_text('**教授**：他寫「教授：」。', s) == '**教授**：他寫「教授：」。'


@pytest.mark.parametrize('role', ['audience', 'uncertain', 'unknown'])
def test_cleanup_never_reassigns_other_or_unresolved_speakers(role):
    s = source(); s['speaker_turns'][1]['role'] = role
    assert cleanup.clean_text(s['text'], s) == s['text']


def prepared(setup, tmp_path):
    store, root, rows, c, pid = legacy_import(setup, tmp_path)
    item = '講道 test'; doc = store.document('a', item)
    s = source()
    store.mutate('a', item, {'version': doc['version'], 'epoch': doc['epoch'],
        'operation_id': 'speaker-fixture-labels', 'operations': [{'kind': 'text', 'id': pid, 'text': s['text']}]})
    # Re-establish the ordinary existing automatic import and semantic binding.
    ev = tmp_path / 'evidence'
    import_bindings_to_review(ev, ev / 'bindings.json', store.folder(item), operation_id='speaker-fixture-import')
    rows, c = store.load(item)
    record = read(store.folder(item) / 'source-record.json')
    source_id = c['paragraph_bindings'][pid]['source_paragraph_id']
    record['layout'] = {'paragraphs': [{'index': source_id, **s}]}
    save_json(store.folder(item) / 'source-record.json', record)
    c = copy.deepcopy(c)
    c['timing_quality'] = {'status': 'qualified', 'source_holds': {pid: {'reason': 'transcript_content_ambiguity'}}}
    from backend.pipeline.source_projection import spoken_source_rows
    visible = next(p for p in spoken_source_rows(rows) if str(p['index']) == pid)
    c['transcript_refinement'] = {'issues': [{'id': 'q', 'paragraph_id': pid, 'old': '原來', 'status': 'needs_human',
        'model_decision': 'needs_human', 'text_sha256': cleanup.text_sha(visible['text'])}]}
    store.commit(item, 'a', 'speaker-fixture-issue', {}, rows, c, 'edit')
    rows, c = store.load(item)
    plan = cleanup.prepare(root, item, 'a', digest(store.document_value(rows, c)), tmp_path / 'cleanup')
    return store, root, item, pid, plan


def test_versioned_cleanup_keeps_bindings_holds_assets_and_is_idempotent(setup, tmp_path):
    store, root, item, pid, plan = prepared(setup, tmp_path)
    before_rows, before_context = store.load(item)
    before = build_slide_material_package(root, item)
    receipt = cleanup.apply(plan)
    rows, context = store.load(item)
    after = build_slide_material_package(root, item)
    assert next(r for r in rows if str(r['index']) == pid)['text'] == '原來。\n\n繼續。'
    assert before['stats'] == after['stats']
    assert context['visual_assets'] == before_context['visual_assets']
    assert context['paragraph_bindings'] == before_context['paragraph_bindings']
    assert context['timing_quality'] == before_context['timing_quality']
    issue = context['transcript_refinement']['issues'][0]
    assert issue['status'] == issue['model_decision'] == 'needs_human'
    assert issue['text_sha256'] != before_context['transcript_refinement']['issues'][0]['text_sha256']
    revision = read(store.folder(item) / 'revisions' / f"{receipt['revision']:08}.json")
    assert cleanup.valid_committed_revision(store, item, revision)
    assert cleanup.apply(plan) == receipt
    assert store.load(item)[1]['revision'] == receipt['revision']


def test_cleanup_rejects_stale_edits_without_overwriting(setup, tmp_path):
    store, root, item, pid, plan = prepared(setup, tmp_path)
    d = store.document('a', item)
    store.mutate('a', item, {'version': d['version'], 'epoch': d['epoch'], 'operation_id': 'speaker-new-human-edit',
        'operations': [{'kind': 'text', 'id': pid, 'text': '人剛改過。'}]})
    with pytest.raises(ReviewError):
        cleanup.apply(plan)
    assert next(r for r in store.load(item)[0] if str(r['index']) == pid)['text'] == '人剛改過。'
    rows, context = store.load(item)
    with pytest.raises(ValueError, match='another source version'):
        cleanup.prepare(root, item, 'a', digest(store.document_value(rows, context)), tmp_path / 'cleanup')
    assert read(tmp_path / 'cleanup/plan.json') == plan


def test_changed_source_proof_cannot_be_replayed_or_reapproved(setup, tmp_path):
    store, root, item, pid, plan = prepared(setup, tmp_path)
    receipt = cleanup.apply(plan)
    path = store.folder(item) / 'corrections' / (plan['operation_id'] + '.json')
    cert = read(path); cert['changes'][0]['after'] += '新增的話。'; save_json(path, cert)
    revision = read(store.folder(item) / 'revisions' / f"{receipt['revision']:08}.json")
    assert not cleanup.valid_committed_revision(store, item, revision)
    after = build_slide_material_package(root, item)
    event=next(e for e in after['events'] if e['event_id']=='e-00')
    assert event['paragraph_bindings']==[]  # invalid oral proof cannot revoke unchanged image evidence
    assert event['explanation_status']=='unbound'


def test_human_reviewed_paragraph_is_protected():
    s = source()
    rows = [{'index': '1', 'text': s['text']}]
    context = {'paragraph_bindings': {'1': {'source_paragraph_id': 's1'}}, 'reviews': {'p:1': {'decision': 'confirmed'}}}
    assert cleanup.changes_for(rows, context, {'layout': {'paragraphs': [{'index': 's1', **s}]}}) == []


def test_questioned_slide_is_not_promoted_by_cleanup(setup, tmp_path):
    store, root, item, pid, _ = prepared(setup, tmp_path)
    d = store.document('a', item)
    store.mutate('a', item, {'version': d['version'], 'epoch': d['epoch'], 'operation_id': 'speaker-slide-question',
        'operations': [{'kind': 'group_review', 'id': 'g-e-00', 'decision': 'question',
                        'content_sha256': d['group_shas']['g-e-00']}]})
    rows, c = store.load(item)
    plan = cleanup.prepare(root, item, 'a', digest(store.document_value(rows, c)), tmp_path / 'questioned')
    assert 'g-e-00' not in plan['preserved_groups']
    cleanup.apply(plan)
    assert store.slide_review_status(item, *store.load(item))['g-e-00']['status'] == 'requires_review'
