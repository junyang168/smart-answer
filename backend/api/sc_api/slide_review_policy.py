"""Read-only exception review: reuse committed automatic slide evidence, never human approval."""
import json
from backend.pipeline.slide_fidelity_policy import punctuation_width_findings_only


def slide_review_status(store, item, rows, context):
    from .transcript_review import digest, file_hash

    def signature(c, script, g):
        ids = g['member_ids']
        assets = {c['occurrences'][sid]['asset_id'] for sid in ids}
        pid = g.get('before_paragraph_id')
        return digest({'target': store.group_target(c, g),
            'occurrences': {sid: c['occurrences'][sid] for sid in ids},
            'assets': {aid: c['visual_assets'][aid] for aid in assets},
            'paragraph': next((r for r in script if r['index'] == pid), None),
            'binding': c['paragraph_bindings'].get(pid)})

    def eligible(c, g):
        if g.get('hidden') or not g.get('before_paragraph_id'):
            return False
        if not g.get('member_ids') or g.get('slide_id') not in g['member_ids']:
            return False
        for sid in g['member_ids']:
            a = c['visual_assets'][c['occurrences'][sid]['asset_id']]
            audit = a.get('fidelity_review', {})
            if a.get('content', {}).get('issues') or any(r.get('uncertain') for r in a.get('content', {}).get('text_regions', [])):
                return False
            width_only = audit.get('status') in {'passed', 'needs_review'} and punctuation_width_findings_only(audit.get('issues'))
            if ((not width_only and (audit.get('status') != 'passed' or audit.get('issues')))
                    or (g.get('needs_review') and not audit.get('repaired') and not width_only)
                    or not a.get('svg_path') or not a.get('svg_sha256')):
                return False
        return True

    # Only an exact committed import postimage establishes automatic evidence.
    # Current mutable flags alone cannot restore approval after an OCR/placement edit.
    proven = {}
    folder = store.folder(item)
    for path in (folder / 'operations').glob('*.json'):
        try:
            op = json.loads(path.read_text())
            if op.get('state') != 'committed':
                continue
            result = op['result']
            rev = json.loads((folder / 'revisions' / f"{int(result['revision']):08}.json").read_text())
            if (rev.get('kind') != 'import_slide_bindings'
                    or digest(rev) != result.get('revision_sha256')
                    or rev.get('operation_id') != op.get('operation_id', path.stem)):
                continue
            c = rev['context']
            imported = {t.get('id') for t in rev.get('change_targets', []) if t.get('kind') == 'attach_visual_slides'}
            for g in c['groups']:
                if g['id'] in imported and eligible(c, g):
                    proven.setdefault(g['id'], set()).add(signature(c, rev['script'], g))
        except (OSError, ValueError, KeyError, TypeError):
            continue

    statuses = {}
    for g in context['groups']:
        target = digest(store.group_target(context, g))
        review = context.get('reviews', {}).get('g:' + g['id'], {})
        status, reason = 'requires_review', '缺少完整自動核對證據，或圖片／閱讀位置已改動'
        issues = [issue for sid in g['member_ids'] for issue in context['visual_assets'][context['occurrences'][sid]['asset_id']].get('fidelity_review', {}).get('issues', [])]
        if issues:
            reason = '；'.join(issues)
        if review.get('sha256') == target:
            status = 'confirmed' if review.get('decision') == 'confirmed' else 'requires_review'
            reason = '人工已確認' if status == 'confirmed' else '人工標記待核／有疑問'
        else:
            try:
                if (eligible(context, g)
                        and signature(context, rows, g) in proven.get(g['id'], set())):
                    intact = True
                    for sid in g['member_ids']:
                        a = context['visual_assets'][context['occurrences'][sid]['asset_id']]
                        for field, sha in [('image', 'image_sha256'), ('svg_path', 'svg_sha256')]:
                            p = (store.root / a[field]).resolve()
                            if (not p.is_relative_to(folder.resolve()) or not p.is_file()
                                    or file_hash(p) != a[sha]):
                                intact = False
                    if intact:
                        status, reason = 'automatic', '原圖忠實度與匯入版面檢查通過，內容及閱讀位置未變'
                        if issues and punctuation_width_findings_only(issues):
                            reason = '僅全形／半形標點差異，依排版容差自動通過；原核對記錄保留'
            except (OSError, ValueError, KeyError, TypeError):
                pass
        statuses[g['id']] = {'status': status, 'sha256': target, 'reason': reason}
    return statuses
