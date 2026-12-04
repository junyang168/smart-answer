"""Project approved passage Units onto existing, source-bound slides and audio.

This reader projects approved whole-argument selections and never generates
slides. Old AI omissions may be superseded by the approved plan; source text
and saved slides remain unchanged. It is opt-in until owner acceptance.
"""
from __future__ import annotations

from itertools import groupby
from copy import deepcopy
from difflib import SequenceMatcher
import json
import hashlib
import re
from pathlib import Path

from backend.pipeline import chapter_exposition as exposition, chapter_slides
from backend.pipeline import original_audio_index as audio
from backend.pipeline.source_projection import LOCATOR_SPACE, project_script


def _reanchor(slides: dict, prescriptions: list, selection: dict) -> tuple[dict, list]:
    """Apply only explicit owner/reviewer sentence-anchor prescriptions.

    Original model slides and verdict remain immutable. No reader-visible words
    change; checked() validates the full derived result against the same source.
    Content findings and ambiguous or out-of-slide anchors remain blocked.
    """
    derived = deepcopy(slides)
    corrections = []
    lines = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
    positions = {line['id']: i for i, line in enumerate(lines)}
    for finding in prescriptions:
        own = [s for s in derived['slides'] if s['first'] == finding['slide']]
        now, proposed = finding['current_sentence'], finding['proposed_sentence']
        if len(own) != 1 or proposed not in positions:
            raise ValueError('Reviewer timing target is not uniquely located')
        slide = own[0]
        points = [p for p in slide['points'] if p['sentence'] == now]
        if (len(points) != 1 or not positions[slide['first']] <= positions[proposed] <= positions[slide['last']]):
            raise ValueError('Reviewer timing target is ambiguous or outside this slide')
        points[0]['sentence'] = proposed
        raw_slide = next(s for s in derived['raw_slides'] if s['first'] == finding['slide'])
        raw_point = [p for p in raw_slide['points'] if p['sentence'] == now and p['text'] == points[0]['text']]
        if len(raw_point) != 1:
            raise ValueError('Raw and normalized timing anchors disagree')
        raw_point[0]['sentence'] = proposed
        corrections.append({'slide': finding['slide'], 'text': points[0]['text'],
                            'from_sentence': now, 'to_sentence': proposed,
                            'authority': finding.get('authority', 'saved_review')})
    if corrections:
        from backend.pipeline.chapter_material import CHAPTERS
        problems, _, checked = chapter_slides.checked(
            derived['raw_slides'], chapter_slides.kept_pieces(selection), CHAPTERS[selection['passage']], slides.get('claim_context'))
        if problems or checked != derived['slides']:
            raise ValueError(f'Reviewed timing correction failed source checks: {problems}')
    return derived, corrections


def reviewed_timing(slides: dict, review: dict, selection: dict) -> tuple[dict, list]:
    prescriptions = [f for f in review['findings'] if chapter_slides.finding_blocks(f)]
    if any(f['kind'] != '出現時間' for f in prescriptions):
        raise ValueError('Supplement still has unresolved content findings')
    if not prescriptions and chapter_slides.review_blocks_publication(review):
        raise ValueError('Blocking review has no mechanically resolvable timing prescription')
    return _reanchor(slides, prescriptions, selection)


def owner_timing(slides: dict, selection: dict) -> tuple[dict, list]:
    from backend.pipeline.chapter_slide_cases import cases_for, timing_corrections, check_cases
    lines = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
    cases = cases_for(selection['lecture'])
    prescriptions = timing_corrections(slides['slides'], cases, lines)
    derived, corrections = _reanchor(slides, prescriptions, selection)
    case_problems = check_cases(derived['slides'], cases, lines)
    if case_problems:
        raise ValueError(f'Saved owner Slide Eval failed: {case_problems}')
    if not corrections:
        from backend.pipeline.chapter_material import CHAPTERS
        problems, _, normalized = chapter_slides.checked(
            derived['raw_slides'], chapter_slides.kept_pieces(selection),
            CHAPTERS[selection['passage']], derived.get('claim_context'))
        if problems or normalized != derived['slides']:
            raise ValueError(f'Saved slide Eval failed: {problems}')
    if not derived.get('claim_context'):
        from backend.pipeline import chapter_slide_eval
        result = chapter_slide_eval.evaluate(derived['slides'], chapter_slides.kept_pieces(selection),
                    candidates=chapter_slide_eval.candidate_chapters(derived['slides'], None))
        if result['problems']:
            raise ValueError(f'Saved slide Eval failed: {result["problems"]}')
    return derived, [{**correction, 'source_text': prescription['source_text'],
                      'requirement': prescription['requirement']}
                     for correction, prescription in zip(corrections, prescriptions, strict=True)]



RETAINED_CLIP_START_TOLERANCE = 0.1


def align_playback_intervals(row: dict) -> dict:
    """Record how long the active slide stays visible within a retained clip."""
    slides = [dict(slide) for slide in row['slides']]
    clips = row['stretches']
    for index, slide in enumerate(slides):
        at = slide['at']
        clip = next((clip for clip in clips if clip['start'] <= at < clip['end']
                     and not clip.get('left_out')), None)
        if clip is None:
            continue
        next_start = slides[index + 1]['at'] if index + 1 < len(slides) else clip['end']
        visible_until = min(next_start, clip['end'])
        slide['seconds'] = max(slide['seconds'], round(visible_until - at, 2))
    transcript = []
    for line in row['transcript']:
        # Two equivalent clocks (or a small retimer drift after transcript migration) can straddle the clip start.
        start = next((clip['start'] for clip in clips
                      if 0 < round(clip['start'] - line['at'], 2) <= RETAINED_CLIP_START_TOLERANCE), line['at'])
        transcript.append({**line, 'at': start})
    return {**row, 'slides': slides, 'transcript': transcript}


def _reviewed_playback_clock(data_root, directory, expected_sha, selection, selection_sha,
                             slides, slides_sha, pieces, timed, duration):
    clock_path = directory / f'{selection["lecture"]}.playback-timing.json'
    if exposition.file_sha256(clock_path) != expected_sha:
        raise ValueError('Reviewed playback timing changed')
    clock = json.loads(clock_path.read_text())
    raw_path = data_root / 'script' / Path(selection['transcript_file']).name
    if (clock.get('schema_version') != 'chapter-reviewed-playback-clock.v1'
            or clock['selection_sha256'] != selection_sha or clock['slides_sha256'] != slides_sha
            or clock['recognition_sha256'] != exposition.file_sha256(raw_path)):
        raise ValueError('Reviewed playback timing does not match its source and slides')
    if len(pieces) != 1:
        raise ValueError('A reviewed playback clock requires one contiguous source piece')
    piece, = pieces
    cues = {cue['index']: cue for cue in json.loads(raw_path.read_text())['entries']}
    first, last = clock['raw_cue_range']
    if first > last or first not in cues or last not in cues:
        raise ValueError('Invalid reviewed recognition cue range')
    begin, finish = cues[first]['start_ms'] / 1000, cues[last]['end_ms'] / 1000
    start, end, body = piece['start'], piece['end'], piece['text']
    if not (0 <= begin < finish <= duration and start < end and body):
        raise ValueError('Invalid reviewed playback interval')
    anchors = audio._align_recognition({'segments': [
        {'text': body, 'start_index': first, 'end_index': last},
    ]}, raw_path, SequenceMatcher)
    timeline = [(0, begin), *((i, t) for i, t in anchors if 0 < i < len(body) and begin <= t <= finish),
                (len(body), finish)]
    if not anchors:
        raise ValueError('Reviewed recognition cues could not be aligned')

    def convert(seconds):
        position = (seconds - start) / (end - start) * len(body)
        return audio._at(timeline, max(0, min(position, len(body))))

    diagram_times = {}
    sentences = {line['id']: line for line in chapter_slides.sentences(pieces)}
    for anchor in clock.get('diagrams', []):
        slide_first, sentence, cue = anchor['slide_first'], anchor['sentence'], anchor['recognition_cue']
        if (slides.get('diagram_timing', {}).get(slide_first, {}).get('sentence') != sentence
                or sentence not in sentences or cue not in cues or not first <= cue <= last):
            raise ValueError('Reviewed diagram timing does not match its sentence and cue')
        slide = next((item for raw, item in zip(slides['slides'], timed, strict=True)
                      if raw['first'] == slide_first and item.get('diagram')), None)
        at = cues[cue]['start_ms'] / 1000
        if slide is None or not convert(slide['diagram']['at']) - .011 <= at < convert(sentences[sentence]['end']):
            raise ValueError('Reviewed diagram cue is outside its sentence')
        key = (slide['title'], slide['diagram']['at'])
        if key in diagram_times:
            raise ValueError('Duplicate reviewed diagram timing')
        diagram_times[key] = round(at, 2)
    return {'retime': convert, 'diagram_times': diagram_times}


def project(plan: dict, recordings: dict, unit_recordings: dict | None = None) -> dict:
    """Keep argument identity distinct from its possibly interrupted playback runs."""
    sections = []
    assigned = set()
    used_ranges = {}
    arranged_by_subunit = plan.get('playback_sequence') == 'subunit'
    excluded = {}
    for item in plan.get('non_argument_exclusions', []):
        lines = recordings[item['source_id']]['lines']
        texts = item['sentences']
        if not texts or item['reason'] != 'opening_announcement':
            raise ValueError('Invalid non-argument exclusion')
        matches = [i for i in range(len(lines) - len(texts) + 1)
                   if [line['text'] for line in lines[i:i + len(texts)]] == texts]
        if len(matches) != 1 or matches[0] != 0:
            raise ValueError('Opening announcement must uniquely match the source beginning')
        excluded.setdefault(item['source_id'], set()).update(line['start'] for line in lines[:len(texts)])
    for passage, unit in plan['units'].items():
        groups = {g['key']: g for g in unit['groups']}
        sub_by_group = {}
        for sub in unit['sub_units']:
            for key in sub['group_keys']:
                if key in assigned or key not in groups:
                    raise ValueError('Duplicate or unknown argument group assignment')
                assigned.add(key)
                sub_by_group[key] = sub
        if set(sub_by_group) != set(groups):
            raise ValueError('Sub-units must cover every selected complete argument')
        wanted = {(g['key'], r['paragraph_key']) for g in groups.values() for r in g['source_ranges']}
        actual = [(r['group_key'], r['paragraph_key']) for r in unit['playback_order']]
        if len(actual) != len(set(actual)) or set(actual) != wanted:
            raise ValueError('Playback has missing or duplicate source paragraphs')
        last_end = {}
        for row in unit['playback_order']:
            source = row['source_id']
            sub_id = sub_by_group[row['group_key']]['id'] if arranged_by_subunit else None
            order_key = (source, sub_id)
            if row['start'] < last_end.get(order_key, 0):
                raise ValueError('Playback must preserve source order')
            last_end[order_key] = row['end']
            if arranged_by_subunit:
                used_ranges.setdefault(source, []).append((row['start'], row['end']))
        seen = set()
        for run_index, ((sid, source), rows) in enumerate(groupby(
                unit['playback_order'], lambda r: (sub_by_group[r['group_key']]['id'], r['source_id'])), 1):
            ranges = list(rows)
            sub = sub_by_group[ranges[0]['group_key']]
            approved = unit_recordings or {}
            recording = approved.get((passage, source, sid)) or approved.get((passage, source), recordings[source])
            lines = [line for line in recording['lines'] if line['start'] not in excluded.get(source, set()) and any(
                r['start'] <= line['start'] < r['end'] for r in ranges)]
            if not lines:
                raise ValueError(f'No existing slide source for Sub-unit {sid}')
            stretches = []
            for line in lines:
                if stretches and abs(stretches[-1]['end'] - line['start']) < .01:
                    stretches[-1]['end'] = line['end']
                else:
                    stretches.append({'start': line['start'], 'end': line['end']})
            value = {'pieces': stretches}
            slides = audio._chapter_slides({'run': value}, recording['slides']).get('run', [])
            if not slides:
                raise ValueError(f'No existing slides for Sub-unit {sid}')
            row = {**recording['media'], 'stretches': stretches,
                   'slides': slides, 'judgements': [],
                   # Keep full precision until the shared audio conversion;
                   # rounding a sentence first can hide it just before clip start.
                   'transcript': [{'at': line['start'], 'end': line['end'], 'text': line['text']} for line in lines],
                   'spoken': [], 'readings': [], 'original_language_events': []}
            row = audio._retimed(recording['retime'], row)
            clip_key = f'{sid}:{run_index}'
            if clips := unit.get('retained_clips', {}).get(clip_key):
                if any(not 0 <= clip['start'] < clip['end'] <= row['media_duration'] for clip in clips):
                    raise ValueError('Invalid retained audio range')
                if any(a['end'] > b['start'] for a, b in zip(clips, clips[1:])):
                    raise ValueError('Retained audio ranges must be ordered')
                if any(not any(clip['start'] - (RETAINED_CLIP_START_TOLERANCE + 0.001) <= line['at'] < clip['end']
                               for clip in clips)
                       for line in row['transcript']):
                    raise ValueError('Retained audio ranges exclude the selected transcript')
                row.update(stretches=clips, seconds=sum(clip['end'] - clip['start'] for clip in clips))
            row = align_playback_intervals(row)
            for before, slide in zip(slides, row['slides'], strict=True):
                if diagram := before.get('diagram'):
                    at = recording.get('diagram_times', {}).get((before['title'], diagram['at']))
                    if at is not None:
                        if not (slide['at'] <= at < slide['at'] + slide['seconds']
                                and any(clip['start'] <= at < clip['end'] for clip in row['stretches'])):
                            raise ValueError('Reviewed diagram cue is outside the visible slide')
                        slide['diagram']['at'] = at
            continued = sid in seen
            sections.append({'passage': f'{passage}-sub-{sid}-run-{run_index}',
                             'unit_id': str(unit['unit_number']),
                             'unit_label': f"Unit {unit['unit_number']} · {unit['passage']} · {unit['title']}",
                             'sub_unit_id': sid, 'continued': continued,
                             'label': f"{sid} {sub['title']}" + ('（續）' if continued else ''),
                             'sermons': [row]})
            seen.add(sid)
    for ranges in used_ranges.values():
        ordered = sorted(ranges)
        if any(left[1] > right[0] for left, right in zip(ordered, ordered[1:])):
            raise ValueError('Playback repeats source audio')
    return {'schema_version': 'wang_original_audio_index_v4', 'passage': 'mat-5-1-48',
            'label': '馬太福音 5', 'source': '紐約靈命進深會',
            'title': 'Unit／Sub-unit 聆聽預覽', 'sermons': [], 'sections': sections,
            'missing_lectures': [], 'selection_preview': True,
            **({'playback_sequence': 'subunit'} if arranged_by_subunit else {})}


def bundle_directory(root: Path, bundle: str) -> Path:
    if not isinstance(bundle, str) or len(bundle) != 64 or any(c not in '0123456789abcdef' for c in bundle):
        raise ValueError('Invalid reviewed slide bundle')
    return root / 'unit-supplements' / bundle


def _installed_bundle(plan_root: Path, bundles_root: Path | None, bundle: str) -> Path:
    """A trial bundles folder first, then the chapter's own (an older plan keeps its bundles there)."""
    for root in (bundles_root, plan_root):
        if root is not None and bundle_directory(root, bundle).is_dir():
            return bundle_directory(root, bundle)
    return bundle_directory(plan_root, bundle)


def published_subunit_path(root: Path, sub_id: str) -> Path:
    if not sub_id or Path(sub_id).name != sub_id or sub_id in {'.', '..'}:
        raise ValueError('Invalid Sub-unit id')
    return root / 'published-subunit-slides' / f'{sub_id}.json'


def subunit_source_revision(unit_passage, sub, groups, entry):
    value = [unit_passage, sub['id'], sub['title'], groups, entry['lecture'],
             entry['source_sha256'], entry.get('changeset')]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def reviewed_unit_recording(directory: Path, unit: dict | None, entry: dict, recording: dict,
                            *, data_root: Path | None = None, timing_sha: str | None = None,
                            unit_argument_sha256: str | None = None) -> dict:
    """Use a Unit's reviewed slides only for the matching original recording."""
    title, source = entry['lecture'], entry['source_id']
    selection_path = directory / f'{title}.selection.json'
    slides_path = directory / f'{title}.slides.json'
    selection = json.loads(selection_path.read_text())
    slides = json.loads(slides_path.read_text())

    series = 'series_source_sha256' in entry
    if series:
        # A series unit is bound to its own argument file; the recording's changeset is not its version.
        if (slides.get('claim_context') or {}).get('unit_argument_sha256') != unit_argument_sha256:
            raise ValueError('Reviewed Unit slides use a different argument layer')
    else:
        argument_version = (slides.get('claim_context') or {}).get('instance', {}).get('change_set_id')
        if entry.get('changeset') and argument_version != entry['changeset']:
            raise ValueError('Reviewed Unit slides use a different argument layer')
    selection_source = entry.get('chapter_selection_source_id', source) if unit is None else source
    if (selection['source_id'] != selection_source or selection['lecture'] != title
            or selection['transcript_sha256'] != entry.get('series_source_sha256', entry['source_sha256'])
            or slides['decisions_sha256'] != exposition.file_sha256(selection_path)):
        raise ValueError('Unit slides do not match their source and selection')
    legacy_clock = False
    if slides.get('semantic_eval'):
        from backend.pipeline.chapter_slide_eval import semantic_eval_problems
        legacy_manifest = data_root / 'chapter_exposition' / 'published-slide-eval-shas.json' if data_root else None
        legacy_shas = json.loads(legacy_manifest.read_text()) if legacy_manifest and legacy_manifest.is_file() else ()
        receipt = directory / f'{title}.semantic-eval.json'
        if problems := semantic_eval_problems(slides_path, selection_path, receipt,
                                              published_legacy_sha256s=legacy_shas, allow_published_policy=True):
            raise ValueError(f'Unit slides failed semantic Eval: {problems}')
        legacy_clock = bool(legacy_shas and exposition.file_sha256(receipt) in legacy_shas)
    else:
        review = json.loads((directory / f'{title}.review.json').read_text())
        if (review['slides_sha256'] != exposition.file_sha256(slides_path)
                or chapter_slides.review_blocks_publication(review)):
            raise ValueError('Unit slides do not match their passing review')
    pieces = chapter_slides.kept_pieces(selection)
    fields = ('source_paragraph_key', 'start', 'end', 'text')
    actual = [(p.get(fields[0]), *(p[k] for k in fields[1:])) for p in pieces]
    if unit is not None:
        expected = sorted(
            (r['paragraph_key'], r['start'], r['end'], r['text'])
            for group in unit['groups'] if group['source_id'] == source
            for r in group['source_ranges'])
        if sorted(actual) != expected:
            raise ValueError('Unit reviewed selection differs from its planned source paragraphs')
    elif not slides.get('semantic_eval'):
        raise ValueError('A chapter-wide slide bundle requires a semantic Eval')
    timed = chapter_slides.placed(selection, slides, legacy_diagram_clock=legacy_clock)[1]
    timing = {}
    if timing_sha is not None:
        if data_root is None:
            raise ValueError('Reviewed playback timing requires the recording data root')
        timing = _reviewed_playback_clock(
            data_root, directory, timing_sha, selection, exposition.file_sha256(selection_path),
            slides, exposition.file_sha256(slides_path), pieces, timed, recording['media']['media_duration'])
    return {**recording, **timing, 'lines': chapter_slides.sentences(pieces), 'slides': timed}


def _legacy_sources(plan: dict) -> set:
    sources = {item['source_id'] for item in plan.get('non_argument_exclusions', [])}
    for unit in plan['units'].values():
        if unit.get('reviewed_slide_bundle'):
            continue
        covered = {key for sub in unit['sub_units'] if sub.get('reviewed_slide_bundle') for key in sub['group_keys']}
        sources.update(group['source_id'] for group in unit['groups'] if group['key'] not in covered)
    return sources


def series_rows_sha256(rows, keys, corrections) -> str:
    """Hash of the published transcript's rows for the paragraphs a series unit uses.

    The series source file and the published transcript hold the same words and times but are
    different files. The plan records this hash when it is compiled (after comparing both); the
    build recomputes it from the published transcript, so a changed transcript is refused.
    A ruled end time applies only while the published row still has the recorded value."""
    wanted = {}
    for key in keys:
        match = re.fullmatch(r'S(\d{4,})', key)
        if not match or not 1 <= int(match[1]) <= len(rows):
            raise ValueError(f'Unknown paragraph: {key}')
        row = rows[int(match[1]) - 1]
        end = row['end_time']
        if (fix := corrections.get(key)):
            if fix['was_end_time'] != end:
                raise ValueError(f'Time correction does not match the published transcript: {key}')
            end = fix['end_time']
        wanted[key] = [row['text'], row['start_time'], end]
    return hashlib.sha256(json.dumps(wanted, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def build(data_root: Path, passage: str, *, plan: dict | None = None,
          subunit_override: tuple[str, Path] | None = None, bundles_root: Path | None = None) -> dict:
    path = data_root / 'chapter_exposition' / passage / 'listening-units.json'
    if plan is None:
        plan = json.loads(path.read_text())
    recordings = {}
    timing_corrections = []
    sermons = audio.Sermons(data_root)
    using_legacy = _legacy_sources(plan)
    for entry in plan['inputs']:
        title, source = entry['lecture'], entry['source_id']
        transcript = data_root / 'script_published' / f'{title}.json'
        if exposition.file_sha256(transcript) != entry['source_sha256']:
            raise ValueError('Unit source changed; selection must be checked again')
        document = {'transcript_id': title, 'title': title, 'source_path': str(transcript)}
        # This new projection consumes paragraph keys, never legacy fragment indices.
        projection = project_script(json.loads(transcript.read_text())['script'])
        if 'series_source_sha256' in entry:
            corrections = {row['paragraph']: row for row in entry.get('time_corrections', [])}
            if series_rows_sha256(projection.spoken_rows, entry['used_paragraph_keys'], corrections) \
                    != entry['used_rows_sha256']:
                raise ValueError('Unit source changed; selection must be checked again')
        document.update(locator_space=LOCATOR_SPACE, source_body_sha256=projection.body_sha256)
        sermon = sermons.load(source, document)
        if not sermon or not sermon.get('media_url'):
            raise ValueError('Unit recording is unavailable')
        recording = {'media': {k: sermon[k] for k in
                               ['source_id', 'transcript_id', 'title', 'media_kind', 'media_url', 'media_duration']},
                     'retime': audio.retimer(sermon, data_root)}
        if source in using_legacy and (bundle := entry.get('reviewed_chapter_bundle')):
            recording = reviewed_unit_recording(bundle_directory(path.parent, bundle), None, entry, recording,
                                                data_root=data_root)
        elif source in using_legacy:
            selection = exposition.load_record(data_root, passage, title, entry['source_sha256'])
            slides = chapter_slides.load_record(data_root, passage, title)
            if selection is None or slides is None:
                raise ValueError('Unit requires matching existing selection and slides')
            slides, owner_corrections = owner_timing(slides, selection)
            timing_corrections.extend({'source_id': source, **c} for c in owner_corrections)
            _, timed = chapter_slides.placed(selection, slides)
            supplement_root = data_root / 'chapter_exposition' / passage / 'unit-supplements'
            extra_selection_path = supplement_root / f'{title}.selection.json'
            # Units-only plans use reviewed bundles for any replacement
            # Subunit. Do not silently add old transcript-only supplements.
            if extra_selection_path.exists() and plan.get('catalog_mode') != 'units_only':
                extra = json.loads(extra_selection_path.read_text())
                extra_slides_path = supplement_root / f'{title}.slides.json'
                extra_slides = json.loads(extra_slides_path.read_text())
                review = json.loads((supplement_root / f'{title}.review.json').read_text())
                if (extra['transcript_sha256'] != entry['source_sha256']
                        or extra_slides['decisions_sha256'] != exposition.file_sha256(extra_selection_path)
                        or review['slides_sha256'] != exposition.file_sha256(extra_slides_path)):
                    raise ValueError('Supplement does not have matching source and review bindings')
                extra_slides, corrections = reviewed_timing(extra_slides, review, extra)
                timing_corrections.extend({'source_id': source, **c} for c in corrections)
                _, additional = chapter_slides.placed(extra, extra_slides)
                timed = sorted(timed + additional, key=lambda slide: slide['at'])
            # Keep the old sentence IDs used to position the existing slides.
            recording.update(lines=chapter_slides.sentences(selection['pieces']), slides=timed)
        recordings[source] = recording
    unit_recordings = {}
    entries = {entry['source_id']: entry for entry in plan['inputs']}
    for unit_passage, unit in plan['units'].items():
        reviewed_subunits = [sub for sub in unit['sub_units'] if sub.get('reviewed_slide_bundle')]
        covered = {key for sub in reviewed_subunits for key in sub['group_keys']}
        scopes = [(None, unit, [g for g in unit['groups'] if g['key'] not in covered])] + [
            (sub['id'], sub, [g for g in unit['groups'] if g['key'] in sub['group_keys']])
            for sub in reviewed_subunits
        ]
        for sub_id, scope, groups in scopes:
            bundle = scope.get('reviewed_slide_bundle')
            if bundle is None:
                continue
            directory = _installed_bundle(path.parent, bundles_root, bundle)
            # A partially superseded Unit bundle still covers the full original
            # selection. Only load recordings actually used as a fallback.
            for source in {g['source_id'] for g in groups}:
                key = (unit_passage, source, sub_id) if sub_id else (unit_passage, source)
                unit_recordings[key] = reviewed_unit_recording(
                    directory, {'groups': groups if sub_id else unit['groups']}, entries[source], recordings[source],
                    data_root=data_root, timing_sha=scope.get('reviewed_playback_timing_sha256'),
                    unit_argument_sha256=scope.get('unit_argument_sha256'))
        for sub in unit['sub_units']:
            sub_id = sub['id']
            pointer = published_subunit_path(path.parent, sub_id)
            published = None
            if subunit_override and subunit_override[0] == sub_id:
                directory = subunit_override[1]
            elif pointer.is_file():
                published = json.loads(pointer.read_text())
                directory = _installed_bundle(path.parent, bundles_root, published['bundle'])
            else:
                continue
            groups = [g for g in unit['groups'] if g['key'] in sub['group_keys']]
            sources = {g['source_id'] for g in groups}
            if len(sources) != 1:
                if published is not None:
                    continue
                raise ValueError('Published Sub-unit slides must match one recording')
            source, = sources
            if published is not None and published.get('source_revision') != subunit_source_revision(
                    unit_passage, sub, groups, entries[source]):
                # A later selection or argument-layer release supersedes
                # the overlay and uses the new plan's reviewed slides.
                continue
            key = (unit_passage, source, sub_id)
            playback = unit_recordings.get(key) or unit_recordings.get((unit_passage, source)) or recordings[source]
            reviewed = reviewed_unit_recording(directory, {'groups': groups}, entries[source], playback,
                                               data_root=data_root,
                                               unit_argument_sha256=sub.get('unit_argument_sha256'))
            # PPT can replace display events only. The lecture owns the
            # selected caption lines, audio ranges, retimer and media URL.
            unit_recordings[key] = {**playback, 'slides': reviewed['slides']}
    result = project(plan, recordings, unit_recordings)
    from backend.api.scripture import format_chinese_reference
    result['passage'] = passage
    if plan.get('catalog_mode') == 'units_only':
        result['catalog_mode'] = 'units_only'
    result['label'] = format_chinese_reference(passage)
    result['program_timing_corrections'] = timing_corrections
    result['resume_version'] = hashlib.sha256(json.dumps({
        **({'catalog_mode': 'units_only'} if plan.get('catalog_mode') == 'units_only' else {}),
        'sources': [(entry['source_id'], entry['source_sha256']) for entry in plan['inputs']],
        'playback': [(s['passage'], [(r['source_id'], r['stretches']) for r in s['sermons']])
                     for s in result['sections']],
    }, sort_keys=True).encode()).hexdigest()
    return result
