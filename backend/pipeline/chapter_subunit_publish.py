"""Install one reviewed PPT bundle without changing the listening plan or lecture media."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from backend.pipeline import (
    chapter_exposition, chapter_listening_cuts, chapter_listening_eval, chapter_listening_units,
    chapter_slide_eval, chapter_subunit_slides,
)
from backend.pipeline.chapter_slide_claims import digest


_PRODUCTION_DATA = Path('/opt/homebrew/var/www/church/web/data')
_DEFAULT_DEPLOY_ROOT = '/opt/homebrew/var/www/smart-answer-deploy'


def _check_production_release(data_root):
    if data_root.resolve() != _PRODUCTION_DATA.resolve():
        return
    active_file = Path(os.getenv('SMART_ANSWER_DEPLOY_ROOT', _DEFAULT_DEPLOY_ROOT)) / 'active-release'
    active = Path(active_file.read_text().strip()).resolve()
    if Path(__file__).resolve().parents[2] != active:
        raise ValueError('Run production content publication from the active deployed release')


def _without_subunit_slides(index, sub_id):
    return {**index, 'sections': [
        {**section, 'sermons': [{k: v for k, v in row.items() if k != 'slides'} for row in section['sermons']]}
        if section.get('sub_unit_id') == sub_id else section
        for section in index['sections']
    ]}


def _check_projection(data_root, passage, plan, sub_id, bundle):
    build = chapter_listening_units.build
    before = chapter_listening_cuts.protect(build(data_root, passage, plan=plan), data_root)
    after = chapter_listening_cuts.protect(
        build(data_root, passage, plan=plan, subunit_override=(sub_id, bundle)), data_root)
    target = [section for section in after['sections'] if section.get('sub_unit_id') == sub_id]
    if not target or any(not row.get('slides') for section in target for row in section['sermons']):
        raise ValueError('Sub-unit has no playable reviewed slides')
    if _without_subunit_slides(after, sub_id) != _without_subunit_slides(before, sub_id):
        raise ValueError('PPT publication would change lecture playback or another Sub-unit')
    displayed = {'sections': target}
    problems = (chapter_listening_eval.playback_alignment_problems(displayed)
                + chapter_listening_eval.diagram_index_problems(displayed, data_root=data_root))
    if problems:
        raise ValueError(f'Sub-unit playback alignment failed: {problems}')
    return {**after, 'sections': target, 'sermons': []}


def publish(data_root: Path, passage: str, sub_id: str, slides: Path, selection: Path,
            receipt: Path, *, apply=False, preview=False, preview_version=None):
    if apply and preview:
        raise ValueError('Choose preview or publication')
    if preview_version and (not apply or not re.fullmatch(r'[a-f0-9]{64}', preview_version)):
        raise ValueError('A preview version requires explicit publication')
    if apply or preview:
        _check_production_release(data_root)
    if not re.fullmatch(r'[a-z0-9]+-\d+-\d+-\d+', passage):
        raise ValueError('Unknown listening chapter')
    plan_path = chapter_subunit_slides.plan_path(data_root, passage)
    before = plan_path.read_bytes()
    plan = json.loads(before)
    lecture, expected = chapter_subunit_slides.subunit_selection(plan, passage, sub_id)
    unit_passage, _, sub, groups = chapter_subunit_slides.find(plan, sub_id)
    entry = next(entry for entry in plan['inputs'] if entry['source_id'] == expected['source_id'])
    source_revision = chapter_listening_units.subunit_source_revision(unit_passage, sub, groups, entry)
    pointer = chapter_listening_units.published_subunit_path(plan_path.parent, sub_id)
    files = {'slides': slides, 'selection': selection, 'semantic-eval': receipt}

    # Snapshot the evaluated bundle. Later writes to an editor's staging
    # directory cannot alter the bytes verified by this invocation.
    with tempfile.TemporaryDirectory(prefix='listening-subunit-') as directory:
        bundle = Path(directory)
        frozen = {key: Path(shutil.copyfile(path, bundle / f'{lecture}.{key}.json'))
                  for key, path in files.items()}
        if json.loads(frozen['selection'].read_text()) != expected:
            raise ValueError('Reviewed selection differs from the published Sub-unit')
        if problems := chapter_slide_eval.semantic_eval_problems(
                frozen['slides'], frozen['selection'], frozen['semantic-eval']):
            raise ValueError(f'Sub-unit semantic Eval did not pass: {problems}')
        hashes = {key: chapter_exposition.file_sha256(path) for key, path in frozen.items()}
        bundle_id = digest(hashes)
        record = {'bundle': bundle_id, 'lecture': lecture, 'source_revision': source_revision, 'files': hashes}

        if not apply:
            index = _check_projection(data_root, passage, plan, sub_id, bundle)
            if preview:
                return _stage_preview(data_root, plan_path, before, passage, sub, record, index)
            return {'status': 'ready', 'sub_unit': sub_id, **record}

        pointer.parent.mkdir(parents=True, exist_ok=True)
        with pointer.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if plan_path.read_bytes() != before:
                raise ValueError('Listening plan changed while publishing')
            index = _check_projection(data_root, passage, plan, sub_id, bundle)
            if preview_version:
                snapshot = _preview_snapshot(passage, sub, record, index)
                stored = preview_root(data_root) / f'{preview_version}.json'
                if (digest(snapshot) != preview_version or not stored.is_file()
                        or json.loads(stored.read_text()) != {**snapshot, 'version': preview_version}):
                    raise ValueError('Publication differs from the saved preview')
            installed = chapter_listening_units.bundle_directory(plan_path.parent, bundle_id)
            installed.parent.mkdir(parents=True, exist_ok=True)
            if not installed.exists():
                with tempfile.TemporaryDirectory(prefix='.ppt-install-', dir=installed.parent) as scratch:
                    incoming = Path(scratch) / 'bundle'
                    shutil.copytree(bundle, incoming)
                    try:
                        os.rename(incoming, installed)
                    except FileExistsError:
                        pass
            if any(chapter_exposition.file_sha256(installed / path.name) != hashes[key]
                   for key, path in frozen.items()):
                raise ValueError('Installed bundle does not match the reviewed files')
            with tempfile.TemporaryDirectory(prefix='.ppt-switch-', dir=pointer.parent) as scratch:
                staged = Path(scratch) / pointer.name
                staged.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
                if plan_path.read_bytes() != before:
                    raise ValueError('Listening plan changed while publishing')
                _check_production_release(data_root)
                if not pointer.exists() or pointer.read_bytes() != staged.read_bytes():
                    os.replace(staged, pointer)
        return {'status': 'published', 'sub_unit': sub_id, **record}


def preview_root(data_root: Path) -> Path:
    return data_root.resolve().parents[1] / 'wang-slide-previews'


def _snapshot_source_ids(payload: dict) -> list[str]:
    playback = payload.get('playback') or {}
    return [
        str(sermon.get('source_id') or '')
        for section in (playback.get('sections') or [])
        for sermon in (section.get('sermons') or [])
        if sermon.get('source_id')
    ]


def _published_versions(root: Path) -> set[str]:
    """Return all preview version SHAs currently referenced in published/catalog.json."""
    catalog_path = root / 'published' / 'catalog.json'
    if not catalog_path.is_file():
        return set()
    try:
        data = json.loads(catalog_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return set()
    versions: set[str] = set()
    if isinstance(data, dict):
        for rows in data.values():
            if isinstance(rows, dict):
                for row in rows.values():
                    if isinstance(row, dict) and isinstance(row.get('version'), str):
                        versions.add(row['version'])
    return versions


def supersede_older_previews(
    root: Path,
    *,
    chapter: str,
    sub_unit: str,
    source: str,
    keep_version: str,
    source_ids: list[str] | None = None,
    series_id: str | None = None,
) -> list[str]:
    """Move older unpublished preview snapshots for the same unit & recording set into root/superseded/.

    Fail-closed guarantees:
    - Never moves any version currently referenced in `published/catalog.json`.
    - Never moves snapshots when either the kept or existing snapshot lacks recording `source_ids`.
    - Never moves snapshots whose `series_id` (when present on both) or `source_ids` differ.
    """
    keep_payload: dict | None = None
    keep_path = root / f'{keep_version}.json'
    if keep_path.is_file():
        try:
            keep_payload = json.loads(keep_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            keep_payload = None
    target_source_ids = list(source_ids) if source_ids is not None else (
        _snapshot_source_ids(keep_payload) if keep_payload is not None else []
    )
    target_series_id = series_id if series_id is not None else (
        str(keep_payload.get('series_id') or '') if keep_payload is not None else ''
    )
    if not target_source_ids:
        return []
    published = _published_versions(root)
    archive = root / 'superseded'
    archived = []
    for existing in sorted(root.glob('*.json')):
        if existing.stem == keep_version or existing.stem in published:
            continue
        try:
            payload = json.loads(existing.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if (payload.get('chapter') == chapter
                and payload.get('sub_unit') == sub_unit
                and payload.get('source') == source):
            existing_series_id = str(payload.get('series_id') or '')
            if target_series_id and existing_series_id and existing_series_id != target_series_id:
                continue
            existing_ids = _snapshot_source_ids(payload)
            if not existing_ids or existing_ids != target_source_ids:
                continue
            archive.mkdir(mode=0o750, exist_ok=True)
            dest = archive / existing.name
            if dest.exists() and dest.read_bytes() == existing.read_bytes():
                existing.unlink()
            else:
                os.replace(existing, dest)
            archived.append(existing.stem)
    return archived


def _preview_snapshot(passage, sub, record, index):
    from backend.api.scripture import format_chinese_reference

    return {'bundle': record['bundle'], 'chapter': passage, 'chapter_label': format_chinese_reference(passage),
            'sub_unit': sub['id'], 'title': sub['title'], 'source': index['source'],
            'files': record['files'], 'playback': index}


def _stage_preview(data_root, plan_path, before, passage, sub, record, index):
    from backend.pipeline.chapter_preview_audio import project

    index = project(index, data_root)
    root = preview_root(data_root)
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    snapshot = _preview_snapshot(passage, sub, record, index)
    version = digest(snapshot)
    with tempfile.TemporaryDirectory(prefix='.preview-', dir=root) as directory:
        staged = Path(directory) / 'preview.json'
        staged.write_text(json.dumps({**snapshot, 'version': version}, ensure_ascii=False))
        if plan_path.read_bytes() != before:
            raise ValueError('Listening plan changed while preparing preview')
        _check_production_release(data_root)
        os.replace(staged, root / f'{version}.json')
    supersede_older_previews(root, chapter=passage, sub_unit=sub['id'], source=index['source'], keep_version=version)
    return {'status': 'preview', 'sub_unit': sub['id'], **record, 'version': version,
            'href': f'/admin/wang/slide-previews?chapter={passage}&version={version}'}


def main():
    from backend.api.config import DATA_BASE_PATH

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('passage')
    parser.add_argument('sub_unit')
    parser.add_argument('slides', type=Path)
    parser.add_argument('selection', type=Path)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('--data-dir', type=Path, default=Path(DATA_BASE_PATH))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--preview', action='store_true')
    parser.add_argument('--preview-version')
    args = parser.parse_args()
    print(json.dumps(publish(args.data_dir, args.passage, args.sub_unit, args.slides,
                             args.selection, args.receipt, apply=args.apply, preview=args.preview,
                             preview_version=args.preview_version), ensure_ascii=False))


if __name__ == '__main__':
    main()
