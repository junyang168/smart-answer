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
    save_json(out / 'script.json', {'paragraphs': ['unchanged words']})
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
