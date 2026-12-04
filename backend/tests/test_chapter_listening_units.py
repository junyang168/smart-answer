import copy
import json
from pathlib import Path

import pytest

from backend.pipeline.chapter_listening_units import project


def example():
    case = json.loads((Path(__file__).parent / 'fixtures/chapter_selection/unit1_sub_units_golden.json').read_text())
    source = case['source_id']
    groups = []
    order = []
    for sub in case['sub_units']:
        gid = sub['group_id']
        key = source + ':' + gid
        ranges = [{'paragraph_key': k, 'start': p['start_time'], 'end': p['end_time']}
                  for k, p in case['paragraphs'].items() if case['owners'][k] == gid]
        groups.append({'key': key, 'source_id': source, 'source_ranges': ranges})
        order.extend({'group_key': key, 'source_id': source, **r} for r in ranges)
    order.sort(key=lambda r: r['start'])
    unit = {'unit_number': 1, 'passage': '太5:1–12', 'title': '八福', 'groups': groups,
            'playback_order': order, 'sub_units': [{**s, 'group_keys': [source + ':' + s['group_id']]}
                                                for s in case['sub_units']]}
    lines = [{'start': r['start'], 'end': r['end'], 'text': case['paragraphs'][r['paragraph_key']]['text']}
             for r in order]
    slides = [{'at': r['start'], 'seconds': r['end'] - r['start'], 'title': r['paragraph_key'],
               'points': [], 'scriptures': [], 'verses': ['mat-5-1-12']} for r in order]
    recordings = {source: {'lines': lines, 'slides': slides, 'retime': lambda t: t + 1,
                           'media': {'source_id': source, 'media_url': '/audio.mp3'}}}
    return {'units': {'mat-5-1-12': unit}}, recordings, case


def test_real_golden_playback_resumes_same_sub_unit_without_repeating_audio():
    plan, recordings, case = example()
    before = copy.deepcopy(plan)
    sections = project(plan, recordings)['sections']
    assert [s['sub_unit_id'] for s in sections] == ['1.1', '1.2', '1.3', '1.2']
    assert [s['continued'] for s in sections] == [False, False, False, True]
    assert sections[-1]['label'].endswith('（續）')
    assert [slide['title'] for s in sections for row in s['sermons'] for slide in row['slides']] == case['expected_kept_paragraphs']
    assert sections[0]['sermons'][0]['stretches'][0]['start'] == 72
    assert sections[0]['sermons'][0]['transcript'][0]['at'] == 72
    assert sections[0]['sermons'][0]['slides'][0]['at'] == 72
    assert plan == before


@pytest.mark.parametrize('fault', ['missing', 'duplicate', 'reordered', 'double_assignment'])
def test_invalid_unit_plan_is_rejected(fault):
    plan, recordings, _ = example()
    unit = plan['units']['mat-5-1-12']
    if fault == 'missing': unit['playback_order'].pop()
    if fault == 'duplicate': unit['playback_order'].append(unit['playback_order'][-1])
    if fault == 'reordered': unit['playback_order'].reverse()
    if fault == 'double_assignment': unit['sub_units'].append(unit['sub_units'][0])
    with pytest.raises(ValueError): project(plan, recordings)


def test_missing_slides_cannot_silently_drop_a_sub_unit():
    plan, recordings, _ = example()
    for recording in recordings.values(): recording['slides'] = []
    with pytest.raises(ValueError, match='No existing slides'): project(plan, recordings)


def test_preview_api_reports_changed_material_instead_of_silently_falling_back(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from backend.api import original_audio
    from backend.api.original_audio import index
    from backend.pipeline import chapter_listening_units
    def changed(*args):
        raise ValueError('source changed')
    unit_plan = tmp_path / 'chapter_exposition' / 'mat-5-1-48' / 'listening-units.json'
    unit_plan.parent.mkdir(parents=True)
    unit_plan.touch()
    monkeypatch.setattr(original_audio, 'DATA_BASE_PATH', tmp_path)
    monkeypatch.setattr(chapter_listening_units, 'build', changed)
    with pytest.raises(HTTPException) as error:
        index('mat-5-1-48', source='紐約靈命進深會', units=True)
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        index('mat-6-1-34', units=True)
    assert error.value.status_code == 404


def timing_example():
    from backend.pipeline import chapter_slides
    from backend.pipeline.chapter_material import CHAPTERS
    selection = {'passage': 'mat-5-1-48',
                 'pieces': [{'id': 'U001', 'text': '甲。乙。丙。', 'start': 0, 'end': 300}],
                 'decisions': [{'id': 'U001', 'keep': True}]}
    raw = [{'first': 'S0001', 'title': '測試', 'verses': '5:1-12',
            'points': [{'sentence': 'S0001', 'text': '甲'}, {'sentence': 'S0003', 'text': '乙'}],
            'scriptures': [], 'inline_notes': []}]
    problems, _, normalized = chapter_slides.checked(raw, chapter_slides.kept_pieces(selection), CHAPTERS['mat-5-1-48'], None)
    assert not problems
    record = {'raw_slides': raw, 'slides': normalized}
    review = {'blocking': True, 'findings': [{'kind': '出現時間', 'slide': 'S0001',
              'current_sentence': 'S0003', 'proposed_sentence': 'S0002', 'timing_blocks': True}]}
    return selection, record, review


def test_reviewer_prescribed_timing_is_mechanical_and_keeps_original_words_and_verdict():
    from backend.pipeline.chapter_listening_units import reviewed_timing
    selection, record, review = timing_example()
    before = copy.deepcopy((record, review))
    derived, corrections = reviewed_timing(record, review, selection)
    assert derived['slides'][0]['points'][1] == {'sentence': 'S0002', 'text': '乙'}
    assert len(corrections) == 1
    assert (record, review) == before
    for old, new in zip(record['slides'], derived['slides'], strict=True):
        assert old['title'] == new['title']
        assert [p['text'] for p in old['points']] == [p['text'] for p in new['points']]
        assert old['scriptures'] == new['scriptures']


@pytest.mark.parametrize('fault', ['content', 'unknown_target', 'ambiguous'])
def test_timing_projection_cannot_resolve_content_or_guess_an_anchor(fault):
    from backend.pipeline.chapter_listening_units import reviewed_timing
    selection, record, review = timing_example()
    if fault == 'content': review['findings'][0]['kind'] = '忠實'
    if fault == 'unknown_target': review['findings'][0]['proposed_sentence'] = 'S9999'
    if fault == 'ambiguous': record['slides'][0]['points'].append(record['slides'][0]['points'][1].copy())
    with pytest.raises(ValueError): reviewed_timing(record, review, selection)


def test_exact_opening_announcement_skip_preserves_following_argument():
    plan, recordings, _ = example()
    source = next(iter(recordings))
    recording = recordings[source]
    intro = {'start': 0, 'end': 20, 'text': '製作機構報幕。'}
    recording['lines'].insert(0, intro)
    plan['non_argument_exclusions'] = [{'source_id': source, 'reason': 'opening_announcement',
                                        'sentences': ['製作機構報幕。']}]
    # Extend the first range only to exercise playback omission within a selected paragraph.
    unit = plan['units']['mat-5-1-12']
    unit['groups'][0]['source_ranges'][0]['start'] = 0
    unit['playback_order'][0]['start'] = 0
    result = project(plan, recordings)
    assert result['sections'][0]['sermons'][0]['transcript'][0]['text'] != intro['text']
    assert [s['sub_unit_id'] for s in result['sections']] == ['1.1', '1.2', '1.3', '1.2']
    plan['non_argument_exclusions'][0]['sentences'] = ['猜測的報幕。']
    with pytest.raises(ValueError, match='uniquely match'): project(plan, recordings)


def test_fractional_first_sentence_remains_inside_its_clip_after_audio_retiming():
    plan, recordings, _ = example()
    recording = next(iter(recordings.values()))
    start = 71.234567
    plan['units']['mat-5-1-12']['groups'][0]['source_ranges'][0]['start'] = start
    plan['units']['mat-5-1-12']['playback_order'][0]['start'] = start
    recording['lines'][0]['start'] = start
    recording['retime'] = lambda t: t * 10
    row = project(plan, recordings)['sections'][0]['sermons'][0]
    assert row['transcript'][0]['at'] == row['stretches'][0]['start'] == round(start * 10, 2)


def test_reviewed_subunit_reads_its_own_audio_clock_and_diagram_cue(tmp_path):
    from backend.pipeline import chapter_listening_units as units, chapter_slides
    from backend.pipeline.chapter_exposition import file_sha256

    plan, recordings, _ = example()
    unit = plan['units']['mat-5-1-12']
    unit['groups'] = unit['groups'][:1]
    unit['playback_order'] = unit['playback_order'][:1]
    unit['sub_units'] = unit['sub_units'][:1]
    group, = unit['groups']
    sub, = unit['sub_units']
    sub['reviewed_slide_bundle'] = 'reviewed'
    assert units._legacy_sources(plan) == set()
    source = group['source_id']
    plan['non_argument_exclusions'] = [{'source_id': source}]
    assert units._legacy_sources(plan) == {source}
    del plan['non_argument_exclusions']
    coarse = unit['playback_order'][0]
    pieces = [{'id': 'U001', **{k: coarse[k] for k in ('start', 'end')},
               'text': '原聲的第一句。這裏講圖上的第二點。'}]
    lines = chapter_slides.sentences(pieces)
    selection = {'lecture': 'lecture', 'transcript_file': 'lecture.json'}
    timed = [{**recordings[source]['slides'][0], 'diagram': {'at': lines[1]['start'], 'sha256': 'art'}}]
    record = {'slides': [{'first': lines[0]['id']}],
              'diagram_timing': {lines[0]['id']: {'sentence': lines[1]['id']}}}
    raw = tmp_path / 'script' / 'lecture.json'
    raw.parent.mkdir()
    raw.write_text(json.dumps({'entries': [
        {'index': 7, 'start_ms': 42000, 'end_ms': 50000, 'text': '原聲的第一句。'},
        {'index': 8, 'start_ms': 50000, 'end_ms': 53000, 'text': '這裏講圖上的'},
        {'index': 9, 'start_ms': 53000, 'end_ms': 59000, 'text': '第二點。'},
    ]}))
    clock_file = tmp_path / 'lecture.playback-timing.json'
    clock_file.write_text(json.dumps({
        'schema_version': 'chapter-reviewed-playback-clock.v1',
        'selection_sha256': 'selection', 'slides_sha256': 'slides', 'recognition_sha256': file_sha256(raw),
        'raw_cue_range': [7, 9], 'diagrams': [{'slide_first': lines[0]['id'],
        'sentence': lines[1]['id'], 'recognition_cue': 9}],
    }))
    timing_sha = file_sha256(clock_file)

    def clock():
        return units._reviewed_playback_clock(tmp_path, tmp_path, timing_sha, selection, 'selection',
                                             record, 'slides', pieces, timed, 100)

    reviewed = {**recordings[source], **clock(), 'lines': lines, 'slides': timed}
    row = project(plan, recordings, {('mat-5-1-12', source, sub['id']): reviewed})['sections'][0]['sermons'][0]
    assert row['stretches'] == [{'start': 42, 'end': 59}]
    assert row['slides'][0]['at'] == row['transcript'][0]['at'] == 42
    assert row['slides'][0]['diagram']['at'] == 53
    assert row['transcript'][1]['at'] == 49
    raw.write_text(raw.read_text() + '\n')
    with pytest.raises(ValueError, match='does not match'):
        clock()


def test_owner_timing_corrects_unique_quote_and_keeps_all_other_owner_cases_enforced(monkeypatch):
    from backend.pipeline.chapter_listening_units import owner_timing
    from backend.pipeline import chapter_slide_cases
    selection, record, _ = timing_example()
    selection['lecture'] = 'test'
    cases = [{'kind': 'point', 'at': 'S0001', 'source_text': '乙。', 'pattern': '乙',
              'point_text': '乙', 'why': 'Follow the spoken sentence'}]
    monkeypatch.setattr(chapter_slide_cases, 'cases_for', lambda lecture, **_: cases)
    before = copy.deepcopy(record)
    derived, corrections = owner_timing(record, selection)
    assert derived['slides'][0]['points'][1]['sentence'] == 'S0002'
    assert corrections[0]['authority'] == 'owner_case'
    assert record == before
    assert owner_timing(derived, selection)[1] == []
    cases.append({'kind': 'no_title', 'pattern': '測試', 'why': 'Unresolved non-timing requirement'})
    with pytest.raises(ValueError): owner_timing(derived, selection)


def test_reviewed_slides_are_scoped_to_the_selected_unit():
    plan, recordings, _ = example()
    source = next(iter(recordings))
    original = project(plan, recordings)['sections']
    replacement = {**recordings[source], 'slides': [
        {**slide, 'title': 'Reviewed for this Unit'} for slide in recordings[source]['slides']
    ]}
    projected = project(plan, recordings, {('mat-5-1-12', source): replacement})['sections']
    assert all(slide['title'] == 'Reviewed for this Unit'
               for section in projected for slide in section['sermons'][0]['slides'])
    assert [section['sermons'][0]['stretches'] for section in original] == [
        section['sermons'][0]['stretches'] for section in projected]
    assert project(plan, recordings)['sections'] == original


def test_reviewed_bundle_cannot_reuse_slides_from_another_argument_layer(tmp_path):
    from backend.pipeline.chapter_listening_units import reviewed_unit_recording

    for name, value in [('selection', {}), ('slides', {
            'claim_context': {'instance': {'change_set_id': 'old'}}}), ('review', {})]:
        (tmp_path / f'lecture.{name}.json').write_text(json.dumps(value))
    with pytest.raises(ValueError, match='different argument layer'):
        reviewed_unit_recording(tmp_path, {}, {
            'lecture': 'lecture', 'source_id': 'source', 'changeset': 'new'}, {})


def test_subunit_bundle_replaces_only_its_own_slides():
    plan, recordings, _ = example()
    source = next(iter(recordings))
    before = project(plan, recordings)['sections']
    replacement = {**recordings[source], 'slides': [
        {**slide, 'title': 'Reviewed replacement'} for slide in recordings[source]['slides']
    ]}
    after = project(plan, recordings, {('mat-5-1-12', source, '1.3'): replacement})['sections']
    assert [s for s in after if s['sub_unit_id'] != '1.3'] == [s for s in before if s['sub_unit_id'] != '1.3']
    assert all(slide['title'] == 'Reviewed replacement' for s in after if s['sub_unit_id'] == '1.3'
               for recording in s['sermons'] for slide in recording['slides'])


def test_retained_audio_range_preserves_existing_clip_and_refreshes_slide_coverage():
    plan, recordings, _ = example()
    passage = 'mat-5-1-12'
    [first, *_] = project(plan, recordings)['sections']
    row = first['sermons'][0]
    clip = row['stretches'][0]
    # Keep the previously approved tail after the candidate's last sentence.
    longer = {**clip, 'end': clip['end'] + 1.5}
    recordings[row['source_id']]['media']['media_duration'] = 100000
    plan['units'][passage]['retained_clips'] = {f"{first['sub_unit_id']}:1": [longer]}
    revised = project(plan, recordings)['sections'][0]['sermons'][0]
    assert revised['stretches'] == [longer]
    assert revised['transcript'] == row['transcript']
    assert revised['slides'][-1]['at'] + revised['slides'][-1]['seconds'] >= longer['end']


def test_retained_audio_range_cannot_cut_a_selected_sentence():
    plan, recordings, _ = example()
    [first, *_] = project(plan, recordings)['sections']
    row = first['sermons'][0]
    clip = row['stretches'][0]
    recordings[row['source_id']]['media']['media_duration'] = 100000
    plan['units']['mat-5-1-12']['retained_clips'] = {
        f"{first['sub_unit_id']}:1": [{**clip, 'start': clip['start'] + 1}]}
    with pytest.raises(ValueError, match='exclude the selected transcript'):
        project(plan, recordings)


def test_retained_audio_range_tolerates_small_retiming_drift_and_snaps_start():
    plan, recordings, _ = example()
    [first, *_] = project(plan, recordings)['sections']
    row = first['sermons'][0]
    clip = row['stretches'][0]
    recordings[row['source_id']]['media']['media_duration'] = 100000
    shifted = {**clip, 'start': round(clip['start'] + 0.05, 2)}
    plan['units']['mat-5-1-12']['retained_clips'] = {f"{first['sub_unit_id']}:1": [shifted]}
    revised = project(plan, recordings)['sections'][0]['sermons'][0]
    assert revised['stretches'] == [shifted]
    assert revised['transcript'][0]['at'] == shifted['start']
