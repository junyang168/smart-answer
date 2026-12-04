"""One read-only report for Unit selection, existing Slide Eval, playback and UI.

No generation, review retries, publication or rewriting of previous verdicts.
Browser evidence must bind the exact displayed input and UI implementation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from datetime import datetime, timezone

from backend.pipeline import chapter_listening_units as units
from backend.pipeline import chapter_slides, chapter_slide_eval
from backend.pipeline import chapter_exposition, chapter_argument_selection
from backend.pipeline.chapter_material import CHAPTERS

ROOT = Path(__file__).resolve().parents[2]
UI_FILES = (
    'web/src/app/resources/wang-repository/audio/ChapterListener.tsx',
    'web/src/app/resources/wang-repository/audio/ChapterSlide.tsx',
    'web/src/app/resources/wang-repository/audio/listeningProgress.ts',
    'web/src/app/resources/wang-repository/audio/listeningClock.ts',
    'web/src/app/resources/wang-repository/audio/listeningUnits.ts',
    'backend/api/original_audio.py',
    'backend/pipeline/chapter_listening_catalog.py',
    'backend/pipeline/chapter_listening_cuts.py',
    'web/src/app/resources/wang-repository/audio/OriginalAudio.tsx',
    'web/src/app/resources/wang-repository/books/[book]/[chapter]/listen/page.tsx',
    'web/src/app/globals.css',
    'web/src/app/layout.tsx',
)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def binding(index):
    files = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in UI_FILES}
    return {'input_sha256': digest({'index': index, 'ui_files': files}),
            'index_sha256': digest(index), 'ui_files': files}


def browser_checks(evidence, expected_binding, *, diagram_shas=()):
    if not evidence:
        return {'status': 'pending', 'problems': ['No bound browser evidence supplied']}
    if evidence.get('input_sha256') != expected_binding['input_sha256']:
        return {'status': 'stale', 'problems': ['Displayed input or UI implementation changed']}
    problems = []
    viewports = evidence.get('viewports', [])
    required = {(390, 844), (375, 667), (320, 568)}
    if {(v.get('width'), v.get('height')) for v in viewports} != required or len(viewports) != 3:
        problems.append('Both mobile layouts and smallest viewport must be measured')
    for view in viewports:
        controls = view.get('controls', [])
        labels = [c.get('text', '') for c in controls]
        if (not any(label in ('播放', '暫停') for label in labels)
                or not all(any(symbol in label for label in labels) for symbol in ('‹', '›', '↺', '↻'))):
            problems.append('Required playback buttons are missing from viewport evidence')
        if (not controls or view.get('overflow') is not False or view.get('slideHeight', 0) <= 0
                or any(c['width'] < 44 or c['height'] < 44 or c['x'] < 0 or c['y'] < 0
                       or c['x'] + c['width'] > view['width'] or c['y'] + c['height'] > view['height']
                       for c in controls)
                or max((c['y'] + c['height'] / 2 for c in controls), default=0)
                   - min((c['y'] + c['height'] / 2 for c in controls), default=0) >= 1):
            problems.append(f"Mobile controls overflow, wrap or lack usable targets: {view.get('width')}")
        if diagram_shas:
            diagrams = view.get('diagrams', [])
            if {d.get('sha256') for d in diagrams} != set(diagram_shas) or len(diagrams) != len(diagram_shas):
                problems.append(f"Diagram browser coverage is incomplete: {view.get('width')}")
            # Owner 2026-11-18: his drawing as drawn (no re-layout, no inverted colours),
            # beside the points, enlargeable, and not before he starts that argument.
            if any(not all(d.get(key) is True for key in ('fits', 'as_drawn', 'points_visible', 'enlarge', 'hidden_before'))
                   for d in diagrams):
                problems.append(f"Diagram is clipped, unreadable or mistimed: {view.get('width')}")
        compact = view.get('width', 999) < 390 and view.get('height', 999) < 600
        if view.get('menuVisible') != (not compact) or view.get('speedVisible') != (not compact):
            problems.append('Wrong regular/compact mobile layout')
    resume = evidence.get('resume', {})
    before, after = resume.get('before_reload'), resume.get('after_reload')
    if (not isinstance(before, (int, float)) or not isinstance(after, (int, float))
            or not math.isfinite(before) or not math.isfinite(after)
            or abs(before - after) >= 1 or resume.get('paused_after_reload') is not True
            or not resume.get('section_before') or resume.get('section_before') != resume.get('section_after')):
        problems.append('Exact-position paused resume was not demonstrated')
    interactions = evidence.get('compact_interactions', {})
    if not all(interactions.get(key) is True for key in ('previous_next', 'slide_scroll', 'transcript_scroll')):
        problems.append('Compact navigation and independent scrolling were not demonstrated')
    return {'status': 'failed' if problems else 'passed', 'problems': problems,
            'evidence': evidence, 'physical_device': 'not_verified'}


def playback_card_problems(catalog):
    """Check the public catalog, including leftover legacy cards and clips."""
    from backend.pipeline.chapter_listening_catalog import has_playback_content

    problems = []
    for section in catalog['sections']:
        key = section['passage']
        playable = False
        for row in section['sermons']:
            for span in row['stretches']:
                if span.get('left_out') or span['end'] <= span['start']:
                    continue
                if not row.get('media_url') or not has_playback_content(row, span):
                    problems.append(
                        f"Unsupported playback clip: {key}, {row['source_id']}, "
                        f"{span['start']}–{span['end']}")
                else:
                    playable = True
        if not playable:
            problems.append(f'Listening card has no playable material: {key}')
    return problems


def catalog_checks(catalog, selected, evidence):
    problems = playback_card_problems(catalog)
    if not catalog.get('unit_navigation'):
        problems.append('Normal chapter entry does not use Unit navigation')
    selected_rows = {s['passage']: s for s in selected['sections']}
    actual = {s['passage']: s for s in catalog['sections']}
    for key, expected in selected_rows.items():
        if key not in actual or actual[key]['sermons'] != expected['sermons']:
            problems.append(f'Normal catalog omitted or changed an approved playback run: {key}')
    for section in catalog['sections']:
        if section['passage'] in selected_rows: continue
        for row in section['sermons']:
            for own in row['stretches']:
                if own.get('left_out'): continue
                for selected_section in selected_rows.values():
                    for other in selected_section['sermons']:
                        if row.get('transcript_id') != other.get('transcript_id'): continue
                        if any(not span.get('left_out') and own['start'] < span['end'] and span['start'] < own['end'] for span in other['stretches']):
                            problems.append('Normal catalog repeats audio already assigned to an approved Unit')
    navigation = (evidence or {}).get('normal_entry', {})
    for required in ('overview_subunits', 'start_link', 'unit_link', 'subunit_link', 'historical_link'):
        if navigation.get(required) is not True:
            problems.append(f'Normal entry browser check missing: {required}')
    return {'status': 'failed' if problems else 'passed', 'problems': problems}


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_URL_PREFIXES = ("/api/public/original-audio/diagrams/", "/web/slide-diagrams/")


def diagram_index_problems(index, *, data_root: Path | None = None):
    problems = []
    for section in index['sections']:
        for recording in section['sermons']:
            prev_title = None
            active_sha = None
            for slide in recording['slides']:
                title = slide.get('title')
                diagram = slide.get('diagram')
                if title != prev_title:
                    prev_title = title
                    active_sha = None
                if active_sha is not None and (not diagram or diagram.get('sha256') != active_sha):
                    problems.append(
                        f"Diagram disappeared across cut on slide: {title} (at={slide['at']})"
                    )
                if not diagram:
                    continue
                active_sha = diagram.get('sha256')
                at = diagram['at']
                if (not at < slide['at'] + slide['seconds']
                        or not any(s['start'] <= at < s['end'] for s in recording['stretches'])
                        or not any(abs(line['at'] - at) < .03 for line in recording['transcript'])):
                    problems.append(f"Diagram is outside its spoken anchor: {slide['title']}")
                if diagram.get('media_type') == 'image/png':
                    sha = diagram.get('sha256', '')
                    src = diagram.get('image_src', '')
                    expected_suffix = f"{sha}.png"
                    if (not isinstance(src, str)
                            or not any(src.startswith(prefix) for prefix in _PNG_URL_PREFIXES)
                            or not src.endswith(expected_suffix)
                            or len(sha) != 64):
                        problems.append(f"PNG diagram URL or sha256 is invalid: {slide['title']}")
                    elif data_root is not None:
                        png_path = Path(data_root) / "slide_diagrams" / expected_suffix
                        if not png_path.is_file():
                            problems.append(f"PNG diagram file is missing: {slide['title']} ({expected_suffix})")
                        else:
                            raw = png_path.read_bytes()
                            if not raw.startswith(_PNG_MAGIC):
                                problems.append(f"PNG diagram file has invalid PNG header: {slide['title']}")
                            elif hashlib.sha256(raw).hexdigest() != sha:
                                problems.append(f"PNG diagram file sha256 mismatch: {slide['title']}")
    return problems



def playback_alignment_problems(index):
    """Check the displayed audio, subtitles and slide intervals on the same clock."""
    problems = []
    for section in index['sections']:
        for row in section['sermons']:
            for line in row['transcript']:
                if not any(s['start'] <= line['at'] < s['end'] for s in row['stretches']):
                    problems.append(f"Sentence outside playback range: {section['label']}")
            for stretch in row['stretches']:
                end = stretch['start']
                for start, finish in sorted((max(stretch['start'], s['at']), min(stretch['end'], s['at'] + s['seconds']))
                                            for s in row['slides'] if s['at'] < stretch['end'] and s['at'] + s['seconds'] > stretch['start']):
                    if start > end + 1: problems.append(f"Slide coverage gap: {section['label']}")
                    end = max(end, finish)
                if end < stretch['end'] - 1: problems.append(f"Slide coverage gap: {section['label']}")
    return problems


def evaluate(data_root, passage, *, evidence=None, catalog=None, expected_versions=None):
    try:
        index = units.build(data_root, passage)
    except (ValueError, OSError) as error:
        return {'schema_version': 'chapter-listening-eval.v1', 'passage': passage,
                'status': 'needs_attention', 'checks': {
                    'selection': {'status': 'blocked'},
                    'slides': {'status': 'failed', 'problems': [str(error)]},
                    'playback': {'status': 'blocked'}, 'ui': {'status': 'blocked'}},
                'new_model_calls': 0, 'publication_decision': False}
    from backend.pipeline import chapter_listening_cuts

    protected = chapter_listening_cuts.protect(index, data_root)
    displayed = catalog if catalog is not None else protected
    current = binding(displayed)
    plan = json.loads((data_root / 'chapter_exposition' / passage / 'listening-units.json').read_text())
    golden = json.loads((ROOT / 'backend/tests/fixtures/chapter_selection/unit1_sub_units_golden.json').read_text())
    unit1 = plan['units'].get(golden['target_section'])
    selection_problems = [
        f"Stale argument version: {entry['lecture']}"
        for entry in plan['inputs']
        if entry['source_id'] in (expected_versions or {})
        and entry.get('changeset') != expected_versions[entry['source_id']]
    ]
    for entry in plan['inputs']:
        try:
            frozen = json.loads(Path(entry['saved_input']).read_text())
            answer_sha = hashlib.sha256(Path(entry['saved_answer']).read_bytes()).hexdigest()
            if (frozen['system'] != chapter_argument_selection.RULES
                    or frozen['request']['source_id'] != entry['source_id']
                    or answer_sha != entry['answer_sha256']):
                selection_problems.append('Selection prompt/input changed or saved answer differs; fresh golden Eval required')
        except (OSError, KeyError, ValueError):
            selection_problems.append('Bound selection input/answer is unavailable')
    if passage == 'mat-5-1-48' and (not unit1
            or [r['paragraph_key'] for r in unit1['playback_order']] != golden['expected_kept_paragraphs']
            or [s['sub_unit_id'] for s in index['sections'] if s['unit_id'] == '1']
            != [r['sub_unit_id'] for r in golden['expected_playback_runs']]
            or {s['id']: [g.rsplit(':', 1)[-1] for g in s['group_keys']] for s in unit1['sub_units']}
            != {s['id']: [s['group_id']] for s in golden['sub_units']}):
        selection_problems.append('Owner golden Unit/Sub-unit identity, coverage or playback order changed')
    normalize = lambda text: ''.join(text.split())
    for unit in plan['units'].values():
        for sub in unit['sub_units']:
            groups = [g for g in unit['groups'] if g['key'] in sub['group_keys']]
            expected = normalize(''.join(r['text'] for g in groups for r in g['source_ranges']))
            for exclusion in plan.get('non_argument_exclusions', []):
                if any(g['source_id'] == exclusion['source_id'] for g in groups):
                    prefix = normalize(''.join(exclusion['sentences']))
                    if expected.startswith(prefix): expected = expected[len(prefix):]
            actual = normalize(''.join(line['text'] for s in index['sections'] if s['sub_unit_id'] == sub['id']
                                       for row in s['sermons'] for line in row['transcript']))
            if actual != expected:
                selection_problems.append(f"Source content missing or added: {sub['id']}")
    slide_results = []
    for entry in plan['inputs']:
        title = entry['lecture']
        if bundle := entry.get('reviewed_chapter_bundle'):
            directory = units.bundle_directory(data_root / 'chapter_exposition' / passage, bundle)
            selection_path = directory / f'{title}.selection.json'
            saved_path = directory / f'{title}.slides.json'
            saved = json.loads(saved_path.read_text())
            receipt = directory / f'{title}.semantic-eval.json'
        else:
            selection_path = chapter_exposition.record_path(data_root, passage, title)
            saved_path = chapter_slides.record_path(data_root, passage, title)
            saved = chapter_slides.load_record(data_root, passage, title)
            receipt = saved_path.with_suffix('.semantic-eval.json')
        selection = json.loads(selection_path.read_text())
        try:
            saved, owner_corrections = units.owner_timing(saved, selection)
            preparation_problems = []
        except ValueError as error:
            owner_corrections, preparation_problems = [], [str(error)]
        context = saved.get('claim_context')
        kept = chapter_slides.kept_pieces(selection)
        problems, _, normalized = chapter_slides.checked(saved['raw_slides'], kept, CHAPTERS[passage], context)
        problems += preparation_problems
        if normalized != saved['slides']:
            problems.append('Stored normalized slides differ from their saved model answer')
        # checked() already runs the existing sentence Eval when context is present.
        if not context:
            problems += chapter_slide_eval.evaluate(saved['slides'], kept,
                candidates=chapter_slide_eval.candidate_chapters(saved['slides'], None))['problems']
        if saved.get('semantic_eval'):
            problems += chapter_slide_eval.semantic_eval_problems(saved_path, selection_path, receipt)
        slide_results.append({'lecture': title, 'status': 'failed' if problems else 'passed',
                              'scope': 'full_saved_slide_record', 'problems': problems,
                              'program_timing_corrections': owner_corrections,
                              'saved_publication': saved.get('publication')})
        folder = data_root / 'chapter_exposition' / passage / 'unit-supplements'
        extra_path = folder / f'{title}.selection.json'
        if extra_path.exists():
            extra = json.loads(extra_path.read_text())
            slides = json.loads((folder / f'{title}.slides.json').read_text())
            review = json.loads((folder / f'{title}.review.json').read_text())
            derived, corrections = units.reviewed_timing(slides, review, extra)
            result = chapter_slide_eval.evaluate(derived['slides'], chapter_slides.kept_pieces(extra),
                candidates=chapter_slide_eval.candidate_chapters(derived['slides'], derived.get('claim_context')),
                context=derived.get('claim_context'))
            slide_results.append({'lecture': title, 'scope': 'missing_slide_supplement',
                'status': 'failed' if result['problems'] else 'passed', **result,
                'original_review': review, 'program_timing_corrections': corrections})
    folder = data_root / 'chapter_exposition' / passage / 'unit-supplements'
    bundles = {scope['reviewed_slide_bundle'] for unit in plan['units'].values()
               for scope in (unit, *unit['sub_units']) if scope.get('reviewed_slide_bundle')}
    for bundle in sorted(bundles):
        for source_path in sorted((folder / bundle).glob('*.slides.json')):
            title = source_path.name.removesuffix('.slides.json')
            record = json.loads(source_path.read_text())
            selection = json.loads(source_path.with_name(f'{title}.selection.json').read_text())
            context = record.get('claim_context')
            result = chapter_slide_eval.evaluate(record['slides'], chapter_slides.kept_pieces(selection),
                candidates=chapter_slide_eval.candidate_chapters(record['slides'], context), context=context)
            if record.get('semantic_eval'):
                result['problems'] += chapter_slide_eval.semantic_eval_problems(
                    source_path, source_path.with_name(f'{title}.selection.json'),
                    source_path.with_name(f'{title}.semantic-eval.json'))
            slide_results.append({'lecture': title, 'scope': 'reviewed_unit_bundle', 'bundle': bundle,
                'status': 'failed' if result['problems'] else 'passed', **result})
    playback_problems = diagram_index_problems(displayed) + chapter_listening_cuts.playback_problems(displayed)
    if displayed.get('soft_deletion_holds'):
        playback_problems.append('Soft-deleted audio still needs boundary verification')
    timing_anchor_checks = []
    for correction in index.get('program_timing_corrections', []):
        if not correction.get('source_text'):
            continue
        rows = [row for section in index['sections'] for row in section['sermons']
                if row['source_id'] == correction['source_id']]
        spoken = {line['at'] for row in rows for line in row['transcript'] if line['text'] == correction['source_text']}
        shown = {point['at'] for row in rows for slide in row['slides'] for point in slide['points']
                 if point['text'] == correction['text']}
        if not spoken and not shown:
            continue  # This source's corrected topic is outside the selected Units.
        passed = len(spoken) == len(shown) == 1 and abs(next(iter(spoken)) - next(iter(shown))) < .03
        timing_anchor_checks.append({'text': correction['text'], 'source_at': sorted(spoken),
                                     'point_at': sorted(shown), 'passed': passed})
        if not passed:
            playback_problems.append('Rendered owner timing correction differs from its spoken source')
    playback_problems += playback_alignment_problems(displayed)
    checks = {'selection': {'status': 'failed' if selection_problems else 'passed', 'problems': selection_problems},
              'slides': {'status': 'failed' if any(r['status'] != 'passed' for r in slide_results) else 'passed', 'records': slide_results},
              'playback': {'status': 'failed' if playback_problems else 'passed', 'problems': playback_problems,
                           'timing_anchor_checks': timing_anchor_checks},
              'ui': browser_checks(evidence, current, diagram_shas={
                  slide['diagram']['sha256'] for section in displayed['sections']
                  for row in section['sermons'] for slide in row['slides'] if slide.get('diagram')
              })}
    if catalog is not None:
        checks['normal_entry'] = catalog_checks(catalog, protected, evidence)
    return {'schema_version': 'chapter-listening-eval.v1', 'passage': passage,
            'evaluated_at': datetime.now(timezone.utc).isoformat(),
            'scope': 'browser_preview_using_saved_reviews_and_current_program_checks',
            'status': 'passed_for_browser_preview' if all(c['status'] == 'passed' for c in checks.values()) else 'needs_attention',
            'binding': current, 'checks': checks, 'deferred': ['Physical iPhone/Safari device acceptance'],
            'new_model_calls': 0, 'publication_decision': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('passage')
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--browser-evidence', type=Path)
    parser.add_argument('--catalog', type=Path, help='Exact saved normal-entry API response for end-to-end evaluation')
    parser.add_argument('--expected-versions', type=Path, help='JSON mapping of source IDs to target argument ChangeSets')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    from backend.api.config import DATA_BASE_PATH
    evidence = json.loads(args.browser_evidence.read_text()) if args.browser_evidence else None
    report = evaluate(args.data_dir or Path(DATA_BASE_PATH), args.passage, evidence=evidence,
                      catalog=json.loads(args.catalog.read_text()) if args.catalog else None,
                      expected_versions=json.loads(args.expected_versions.read_text()) if args.expected_versions else None)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'checks': {k: v['status'] for k, v in report['checks'].items()},
                      'report': str(args.output)}, ensure_ascii=False))
    return 0 if report['status'] == 'passed_for_browser_preview' else 1


if __name__ == '__main__':
    raise SystemExit(main())
