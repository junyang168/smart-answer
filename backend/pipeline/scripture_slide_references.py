"""Optional Editor-only scripture PNGs, separate from argument-source admission."""
import copy
import json
import re
from pathlib import Path
from urllib.parse import quote

from backend.api.sc_api.transcript_review import ReviewStore, ReviewError, digest, file_hash, read

POLICY = 'editor-scripture-references.v1'


def install(store, item, source_run, actor):
    run = Path(source_run).resolve()
    parts = sorted(run.glob('part-*/alignment/editor_slide_bindings.json'))
    if not parts:
        return {'references': 0}
    original = read(run / 'context.json')
    source = (original or {}).get('source_video_sha256')
    snapshot = None
    if original and not source:
        snapshot = read(run / 'snapshot.json')
        frozen_rows = read(run / 'script.json')
        if (not snapshot or snapshot.get('item') != item
                or snapshot.get('script') != file_hash(run / 'script.json')
                or snapshot.get('context') != file_hash(run / 'context.json')
                or snapshot.get('version') != digest(store.document_value(frozen_rows, original))):
            raise ValueError('Legacy video identity requires the exact verified runner snapshot')
        source = snapshot.get('source')
    if not original or not re.fullmatch('[a-f0-9]{64}', str(source or '')):
        raise ValueError('Scripture references require a verified original video identity')
    source_item = (original.get('source_metadata') or {}).get('item')
    if source_item and source_item != item:
        raise ValueError('Saved scripture references belong to another sermon')
    script_sha = file_hash(run / 'script.json')
    context_sha = file_hash(run / 'context.json')
    references = []
    seen = set()
    for path in parts:
        decisions = read(path)
        evidence_path = path.parent.parent / 'evidence/slide_evidence.json'
        evidence = read(evidence_path)
        if (decisions.get('transcript_sha256') != script_sha
                or decisions.get('slide_evidence_sha256') != file_hash(evidence_path)
                or (decisions.get('context_sha256') and decisions['context_sha256'] != context_sha)
                or evidence['source_video_sha256'] != source):
            raise ValueError('Saved scripture-reference source proof changed')
        assets = {a['asset_id']: a for a in evidence['assets']}
        events = {o['event_id']: o for o in evidence['occurrences']}
        for b in decisions['bindings']:
            if b['category'] != 'pure_scripture_only' or b['important']:
                continue
            sid = b['event_id']; pid = b.get('aligned_paragraph_id')
            if not re.fullmatch(r'[A-Za-z0-9_-]+', sid) or sid in seen:
                raise ValueError('Duplicate or invalid scripture event')
            seen.add(sid)
            if pid not in original['paragraph_bindings']:
                continue  # No invented reading position or semantic binding.
            event = events[sid]; asset = assets[event['asset_id']]
            if b['asset_id'] != asset['asset_id'] or b['time_ms'] != event['time_ms']:
                raise ValueError('Scripture reference event changed')
            png = (evidence_path.parent / asset['original_image']).resolve(strict=True)
            sha = asset['image_sha256']
            if not png.is_relative_to(run) or not re.fullmatch('[a-f0-9]{64}', sha) or file_hash(png) != sha:
                raise ValueError('Scripture reference PNG changed')
            references.append({'event_id': sid, 'image_sha256': sha, 'time_ms': event['time_ms'],
                'capture_ms': event.get('capture_ms', event['time_ms']),
                'source_paragraph_id': original['paragraph_bindings'][pid]['source_paragraph_id'],
                'role': 'scripture_reference_only', 'alignment_role': 'layout_anchor_only',
                'alignment_sha256': file_hash(path), 'evidence_sha256': file_hash(evidence_path),
                '_png': png})
    references.sort(key=lambda r: (r['time_ms'], r['event_id']))
    catalog = {'policy': POLICY, 'item': item, 'source_video_sha256': source,
               'references': [{k: v for k, v in r.items() if k != '_png'} for r in references]}
    operation = 'scripture-references-' + digest(catalog)[:24]
    catalog['operation_id'] = operation
    request = {'catalog_sha256': digest(catalog)}
    with store.lock(item):
        _, permissions = store.require(actor, item, write=False)
        if not permissions.intersection({'write_owned_item', 'write_any_item'}):
            raise ReviewError(403, '沒有寫入經文參考頁的權限')
        rows, current = store.load(item)
        if snapshot and not current.get('source_video_sha256'):
            if rows != frozen_rows or current['paragraph_bindings'] != original['paragraph_bindings']:
                raise ReviewError(409, '舊稿已變更，不能補入此影片來源')
            updated = copy.deepcopy(current)
            updated['source_video_sha256'] = source
            identity_operation = 'bind-slide-video-' + digest(snapshot)[:24]
            store.commit(item, actor, identity_operation,
                {'version': digest(store.document_value(rows, current)),
                 'snapshot_sha256': file_hash(run / 'snapshot.json'),
                 'operations': [{'kind': 'bind_slide_video_identity', 'id': 'video'}]},
                rows, updated, 'bind_slide_video_identity')
            _, current = store.load(item)
        if current.get('source_video_sha256') != catalog['source_video_sha256']:
            raise ReviewError(409, '經文參考頁與目前影片來源不同')
        prior = store.receipt(item, operation, actor, request)
        target = store.folder(item) / 'scripture-references.json'
        if prior:
            if file_hash(target) != prior['catalog_sha256']:
                raise ReviewError(409, '經文參考目錄版本已變更')
            return prior
        folder = store.folder(item) / 'scripture-reference-assets'; folder.mkdir(exist_ok=True)
        for r in references:
            dest = folder / (r['image_sha256'] + '.png')
            if not dest.exists():
                try:
                    with dest.open('xb') as stream:
                        stream.write(r['_png'].read_bytes())
                except FileExistsError:
                    pass
            if file_hash(dest) != r['image_sha256']:
                raise ReviewError(409, '經文參考原圖版本不一致')
        result = {'references': len(references), 'catalog_sha256': digest(catalog), 'operation_id': operation}
        # A sidecar-only journal: no revision, script/context, review or source SHA changes.
        return store.execute(item, operation, {'state': 'prepared', 'actor': actor,
            'request_sha256': digest(request), 'result': result,
            'files': [store.journal_entry(target, catalog, item)]})


def catalog(store, item, context):
    data = read(store.folder(item) / 'scripture-references.json')
    if data is None:
        return {'references': []}
    operation = data.get('operation_id', '')
    if not re.fullmatch(r'scripture-references-[a-f0-9]{24}', operation):
        raise ReviewError(409, '經文參考目錄缺少提交證明')
    receipt = read(store.folder(item) / 'operations' / (operation + '.json'), {})
    if (data.get('policy') != POLICY or data.get('item') != item
            or receipt.get('state') != 'committed' or receipt.get('result', {}).get('catalog_sha256') != digest(data)
            or context.get('source_video_sha256') != data.get('source_video_sha256')):
        raise ReviewError(409, '經文參考目錄與來源版本不一致')
    return data


def listing(store, item, actor, *, asset_url_prefix='/api/sc_api/review_document'):
    with store.lock(item):
        store.require(actor, item); rows, context = store.load(item)
        data = catalog(store, item, context)
        visible = {str(r['index']) for r in rows if r.get('type') not in ('subtitle', 'comment')}
        positions = {}
        for pid, binding in context['paragraph_bindings'].items():
            if pid in visible:
                positions.setdefault(str(binding['source_paragraph_id']), []).append(pid)
        from backend.pipeline.scripture_reference_materials import load_materials
        materials=load_materials(store,item,data)
        result = []
        for r in data['references']:
            candidates = positions.get(str(r['source_paragraph_id']), [])
            if len(candidates) != 1:
                continue
            material=materials.get(r['event_id'])
            md=(material or {}).get('markdown')
            markdown=md.get('verified') if md and not material.get('human_review') else None
            result.append({**r, 'before_paragraph_id': candidates[0],
                'markdown':markdown,'markdown_status':'pending_human' if material and material.get('human_review') else 'reviewed' if markdown else 'missing',
                'href': f'{asset_url_prefix}/{quote(item, safe="")}/scripture_references/{r["event_id"]}/image'})
        return {'references': result}


def image_path(store, item, event_id, actor):
    with store.lock(item):
        store.require(actor, item); _, context = store.load(item)
        row = next((r for r in catalog(store, item, context)['references'] if r['event_id'] == event_id), None)
        if not row:
            raise ReviewError(404, '找不到經文參考頁')
        sha = row['image_sha256']
        if not re.fullmatch('[a-f0-9]{64}', sha):
            raise ReviewError(409, '原圖識別不正確')
        path = store.folder(item) / 'scripture-reference-assets' / (sha + '.png')
        if not path.resolve().is_relative_to(store.folder(item).resolve()) or file_hash(path) != sha:
            raise ReviewError(409, '經文參考原圖版本不一致')
        return path


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--item', required=True)
    parser.add_argument('--source-run', type=Path, required=True)
    parser.add_argument('--actor', required=True)
    args = parser.parse_args()
    print(json.dumps(install(ReviewStore(args.root), args.item, args.source_run, args.actor), ensure_ascii=False))


if __name__ == '__main__':
    main()
