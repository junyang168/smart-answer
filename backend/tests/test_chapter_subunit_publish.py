import json

import pytest

from backend.pipeline import (
    chapter_exposition, chapter_listening_units, chapter_slide_eval, chapter_slides,
    chapter_subunit_publish, chapter_subunit_slides,
)


@pytest.fixture
def prepared_subunit(tmp_path, monkeypatch):
    passage = 'mat-5-1-48'
    sub_id = '3.2'
    lecture = 'Lecture'
    data = tmp_path / 'data'
    transcript = data / 'script_published' / f'{lecture}.json'
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"script": []}')
    source_sha = chapter_exposition.file_sha256(transcript)
    source_ranges = [
        {'paragraph_key': 'P1', 'start': 0, 'end': 10, 'text': '第一段。'},
        {'paragraph_key': 'P2', 'start': 10, 'end': 20, 'text': '第二段。'},
    ]
    groups = [{'key': f'g{i}', 'source_id': 'src', 'source_ranges': [r]}
              for i, r in enumerate(source_ranges, 1)]
    parent = 'mat-5-17-20'
    plan = {
        'inputs': [{'lecture': lecture, 'source_id': 'src', 'source_sha256': source_sha, 'changeset': 'reviewed'}],
        'units': {parent: {
            'unit_number': 3, 'passage': parent, 'title': '律法',
            'groups': groups,
            'sub_units': [{'id': sid, 'title': sid, 'group_keys': [g['key']]}
                          for sid, g in zip((sub_id, '3.3'), groups, strict=True)],
            'playback_order': [{**r, 'source_id': 'src', 'group_key': group['key']}
                               for r, group in zip(source_ranges, groups, strict=True)],
        }},
        'chapter_summary': {'title': '已驗收摘要'},
    }
    plan_path = chapter_subunit_slides.plan_path(data, passage)
    plan_path.parent.mkdir(parents=True)
    plan_path.write_text(json.dumps(plan))

    media = dict(source_id='src', transcript_id=lecture, title=lecture, media_kind='audio',
                 media_url='/web/video/lecture.mp3', media_duration=30)

    class Sermons:
        def __init__(self, data_root):
            pass

        def load(self, source, document):
            return media

    monkeypatch.setattr(chapter_listening_units.audio, 'Sermons', Sermons)
    monkeypatch.setattr(chapter_listening_units.audio, 'retimer', lambda *a: lambda t: t + 1)
    pieces = [{**r, 'id': r['paragraph_key']} for r in source_ranges]
    monkeypatch.setattr(chapter_exposition, 'load_record', lambda *a: {
        'lecture': lecture, 'pieces': pieces, 'decisions': [{'id': r['id'], 'keep': True} for r in pieces],
    })
    monkeypatch.setattr(chapter_listening_units, 'owner_timing', lambda record, selection: (record, []))
    monkeypatch.setattr(chapter_slides, 'load_record', lambda *a: {'kind': 'old', 'slides': []})
    old_slides = [{'at': r['start'], 'seconds': 10, 'title': r['text'], 'points': [], 'scriptures': [], 'verses': []}
                  for r in source_ranges]
    replacement = [{**old_slides[0], 'title': '已驗收的新投影片'}]
    monkeypatch.setattr(chapter_slides, 'placed',
                        lambda selection, record, **k: (None, old_slides if record.get('kind') == 'old' else replacement))

    _, selection = chapter_subunit_slides.subunit_selection(plan, passage, sub_id)
    files = {k: tmp_path / f'{k}.json' for k in ('slides', 'selection', 'receipt')}
    files['selection'].write_text(json.dumps(selection))
    record = {'lecture': lecture, 'model': 'writer', 'semantic_eval': chapter_slide_eval.SEMANTIC_SCHEMA_VERSION,
              'claim_context': {'instance': {'change_set_id': 'reviewed'}}, 'slides': [{'first': 'S0001'}],
              'decisions_sha256': chapter_exposition.file_sha256(files['selection'])}
    files['slides'].write_text(json.dumps(record))
    receipt = chapter_slide_eval.with_run({
        'schema_version': chapter_slide_eval.SEMANTIC_SCHEMA_VERSION,
        'slides_sha256': chapter_slide_eval.semantic_slide_sha256(files['slides']),
        'selection_sha256': record['decisions_sha256'],
        'checks': [{'slide': 'S0001', 'criterion': key, 'passed': True, 'evidence': '驗收'}
                   for key in chapter_slide_eval.SEMANTIC_CRITERIA],
    })
    files['receipt'].write_text(json.dumps(receipt))
    return data, passage, sub_id, plan_path, files


def test_publish_switches_only_one_subunit_ppt_and_keeps_lecture_playback(prepared_subunit):
    data, passage, sub_id, plan, files = prepared_subunit
    original_plan = plan.read_bytes()
    original = chapter_listening_units.build(data, passage)
    pointer = chapter_listening_units.published_subunit_path(plan.parent, sub_id)

    preview = chapter_subunit_publish.publish(data, passage, sub_id, **files)
    assert preview['status'] == 'ready' and not pointer.exists()
    assert not (plan.parent / 'unit-supplements').exists()
    result = chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True)
    assert result['status'] == 'published' and result['bundle'] == preview['bundle']
    assert plan.read_bytes() == original_plan
    assert json.loads(pointer.read_text())['bundle'] == result['bundle']
    published = chapter_listening_units.build(data, passage)
    assert published['sections'][1] == original['sections'][1]
    current = published['sections'][0]['sermons'][0]
    prior = original['sections'][0]['sermons'][0]
    assert current['slides'][0]['title'] == '已驗收的新投影片'
    assert {**current, 'slides': prior['slides']} == prior
    assert published['resume_version'] == original['resume_version']
    assert chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True) == result

    changed = json.loads(original_plan)
    changed['inputs'][0]['changeset'] = 'different-approved-argument-layer'
    plan.write_text(json.dumps(changed))
    assert chapter_listening_units.build(data, passage) == original


def test_unbound_receipt_cannot_replace_a_published_subunit(prepared_subunit):
    data, passage, sub_id, plan, files = prepared_subunit
    chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True)
    pointer = chapter_listening_units.published_subunit_path(plan.parent, sub_id)
    before = pointer.read_bytes()
    record = json.loads(files['slides'].read_text())
    files['slides'].write_text(json.dumps({**record, 'changed': True}))
    with pytest.raises(ValueError, match='different slide version'):
        chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True)
    assert pointer.read_bytes() == before


def test_staff_preview_is_private_and_matches_the_published_player(prepared_subunit, tmp_path, monkeypatch):
    data, passage, sub_id, plan, files = prepared_subunit
    root = tmp_path / 'private-previews'
    monkeypatch.setattr(chapter_subunit_publish, 'preview_root', lambda _: root)
    pointer = chapter_listening_units.published_subunit_path(plan.parent, sub_id)
    original = chapter_listening_units.build(data, passage)

    ready = chapter_subunit_publish.publish(data, passage, sub_id, **files, preview=True)
    assert ready['status'] == 'preview'
    assert not pointer.exists() and chapter_listening_units.build(data, passage) == original
    snapshot = json.loads((root / f"{ready['version']}.json").read_text())
    assert snapshot['chapter'] == passage and snapshot['sub_unit'] == sub_id
    assert len(snapshot['playback']['sections']) == 1
    with pytest.raises(ValueError, match='differs from the saved preview'):
        chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True, preview_version='0'*64)
    assert not pointer.exists()

    chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True, preview_version=ready['version'])
    published = chapter_listening_units.build(data, passage)
    assert snapshot['playback']['sections'] == [
        section for section in published['sections'] if section['sub_unit_id'] == sub_id
    ]


def test_production_apply_requires_running_release(prepared_subunit, monkeypatch, tmp_path):
    data, passage, sub_id, plan, files = prepared_subunit
    monkeypatch.setattr(chapter_subunit_publish, '_PRODUCTION_DATA', data)
    monkeypatch.setenv('SMART_ANSWER_DEPLOY_ROOT', str(tmp_path))
    (tmp_path / 'active-release').write_text(str(tmp_path / 'old-release'))
    assert chapter_subunit_publish.publish(data, passage, sub_id, **files)['status'] == 'ready'
    with pytest.raises(ValueError, match='active deployed release'):
        chapter_subunit_publish.publish(data, passage, sub_id, **files, apply=True)
    assert not chapter_listening_units.published_subunit_path(plan.parent, sub_id).exists()


def test_supersede_older_previews_keeps_only_latest_for_same_unit(tmp_path):
    root = tmp_path / 'wang-slide-previews'
    root.mkdir()
    old_same = root / 'old111.json'
    new_same = root / 'new222.json'
    other_unit = root / 'oth333.json'
    pb = {'sections': [{'sermons': [{'source_id': '2020-01-01 lecture'}]}]}
    old_same.write_text(json.dumps({'chapter': 'mat-16-1-28', 'sub_unit': 'U06', 'source': '紐約靈命進深會', 'version': 'old111', 'playback': pb}))
    new_same.write_text(json.dumps({'chapter': 'mat-16-1-28', 'sub_unit': 'U06', 'source': '紐約靈命進深會', 'version': 'new222', 'playback': pb}))
    other_unit.write_text(json.dumps({'chapter': 'mat-16-1-28', 'sub_unit': 'U05', 'source': '紐約靈命進深會', 'version': 'oth333', 'playback': pb}))

    archived = chapter_subunit_publish.supersede_older_previews(
        root, chapter='mat-16-1-28', sub_unit='U06', source='紐約靈命進深會', keep_version='new222'
    )
    assert archived == ['old111']
    assert not old_same.exists()
    assert (root / 'superseded' / 'old111.json').is_file()
    assert new_same.is_file()
    assert other_unit.is_file()


def test_supersede_older_previews_never_moves_published_version(tmp_path):
    """Any version referenced in published/catalog.json must never be moved to superseded/."""
    root = tmp_path / 'wang-slide-previews'
    (root / 'published').mkdir(parents=True)
    pb = {'sections': [{'sermons': [{'source_id': '2021-01-01 lecture'}]}]}
    pub_ver = root / 'pub111.json'
    unpub_old = root / 'old222.json'
    new_ver = root / 'new333.json'
    for f, ver in [(pub_ver, 'pub111'), (unpub_old, 'old222'), (new_ver, 'new333')]:
        f.write_text(json.dumps({'chapter': 'mat-8-1-34', 'sub_unit': 'U02', 'source': '紐約靈命進深會', 'version': ver, 'playback': pb}))
    (root / 'published' / 'catalog.json').write_text(json.dumps({
        '2021-nysc-matthew-8': {'U02': {'version': 'pub111'}}
    }))

    archived = chapter_subunit_publish.supersede_older_previews(
        root, chapter='mat-8-1-34', sub_unit='U02', source='紐約靈命進深會', keep_version='new333'
    )
    assert archived == ['old222']
    assert pub_ver.is_file()
    assert new_ver.is_file()
    assert not unpub_old.exists()


def test_supersede_older_previews_is_fail_closed_without_source_ids_or_when_series_differs(tmp_path):
    """Missing source_ids or mismatched series_id must never archive another snapshot."""
    root = tmp_path / 'wang-slide-previews'
    root.mkdir()
    no_ids_old = root / 'noid1.json'
    no_ids_new = root / 'noid2.json'
    no_ids_old.write_text(json.dumps({'chapter': 'rom-4-1-25', 'sub_unit': 'U11', 'source': 'Ruxin', 'version': 'noid1'}))
    no_ids_new.write_text(json.dumps({'chapter': 'rom-4-1-25', 'sub_unit': 'U11', 'source': 'Ruxin', 'version': 'noid2'}))
    assert chapter_subunit_publish.supersede_older_previews(
        root, chapter='rom-4-1-25', sub_unit='U11', source='Ruxin', keep_version='noid2'
    ) == []
    assert no_ids_old.is_file()

    pb = {'sections': [{'sermons': [{'source_id': 'shared-lecture'}]}]}
    s1 = root / 's1.json'
    s2 = root / 's2.json'
    s1.write_text(json.dumps({'chapter': 'rom-4-1-25', 'sub_unit': 'U11', 'source': 'Ruxin', 'series_id': 'series-A', 'version': 's1', 'playback': pb}))
    s2.write_text(json.dumps({'chapter': 'rom-4-1-25', 'sub_unit': 'U11', 'source': 'Ruxin', 'series_id': 'series-B', 'version': 's2', 'playback': pb}))
    assert chapter_subunit_publish.supersede_older_previews(
        root, chapter='rom-4-1-25', sub_unit='U11', source='Ruxin', keep_version='s2', series_id='series-B'
    ) == []
    assert s1.is_file()


def test_supersede_older_previews_preserves_other_series_with_same_chapter_and_unit(tmp_path):
    """Romans 4 U10 (rom-3-1-31, Ruxin) must NOT supersede Romans 2 U10 (rom-3-1-31, Ruxin) with different recordings."""
    root = tmp_path / 'wang-slide-previews'
    root.mkdir()
    rom2_u10 = root / 'rom2u10.json'
    rom4_u10_old = root / 'rom4old.json'
    rom4_u10_new = root / 'rom4new.json'
    rom2_u10.write_text(json.dumps({
        'chapter': 'rom-3-1-31', 'sub_unit': 'U10', 'source': 'Ruxin', 'version': 'rom2u10',
        'playback': {'sections': [{'sermons': [{'source_id': '2014-11-30 lecture'}]}]},
    }))
    rom4_u10_old.write_text(json.dumps({
        'chapter': 'rom-3-1-31', 'sub_unit': 'U10', 'source': 'Ruxin', 'version': 'rom4old',
        'playback': {'sections': [{'sermons': [{'source_id': '2015-11-28 lecture'}]}]},
    }))
    rom4_u10_new.write_text(json.dumps({
        'chapter': 'rom-3-1-31', 'sub_unit': 'U10', 'source': 'Ruxin', 'version': 'rom4new',
        'playback': {'sections': [{'sermons': [{'source_id': '2015-11-28 lecture'}]}]},
    }))

    archived = chapter_subunit_publish.supersede_older_previews(
        root, chapter='rom-3-1-31', sub_unit='U10', source='Ruxin', keep_version='rom4new'
    )
    assert archived == ['rom4old']
    assert rom2_u10.is_file()
    assert rom4_u10_new.is_file()
    assert not rom4_u10_old.exists()
