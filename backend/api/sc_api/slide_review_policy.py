"""Read-only exception review: reuse committed automatic slide evidence, never human approval."""
import json
from backend.pipeline.slide_fidelity_policy import punctuation_width_findings_only


def committed_slide_imports(store, item):
    """Read each committed import once, verifying its immutable receipt/postimage."""
    from .transcript_review import digest, file_hash
    folder=store.folder(item);result=[]
    for path in (folder/'operations').glob('*.json'):
        try:
            op=json.loads(path.read_text())
            if op.get('state')!='committed':continue
            receipt=op['result']
            rev_path=folder/'revisions'/f"{int(receipt['revision']):08}.json"
            rev=json.loads(rev_path.read_text())
            if (rev.get('kind') not in ('import_slide_bindings','apply_transcript_corrections','normalize_speaker_labels')
                    or int(rev.get('revision',-1))!=int(receipt['revision'])
                    or digest(rev)!=receipt.get('revision_sha256')
                    or rev.get('operation_id')!=op.get('operation_id',path.stem)):
                continue
            if rev.get('kind')=='apply_transcript_corrections':
                from backend.pipeline.transcript_slide_refinement import valid_committed_revision
                if not valid_committed_revision(store,item,rev):continue
            if rev.get('kind')=='normalize_speaker_labels':
                from backend.pipeline.transcript_speaker_label_cleanup import valid_committed_revision
                if not valid_committed_revision(store,item,rev):continue
            result.append({'snapshot':rev,'snapshot_sha256':receipt['revision_sha256'],
                           'operation_sha256':file_hash(path),'operation_id':rev['operation_id']})
        except (OSError,ValueError,KeyError,TypeError):continue
    return sorted(result,key=lambda r:int(r['snapshot']['revision']),reverse=True)


def slide_review_status(store, item, rows, context, *, committed_imports=None):
    from .transcript_review import digest, file_hash
    from backend.pipeline.slide_material_resolution import valid_resolution

    def signature(c, script, g):
        ids = g['member_ids']
        assets = {c['occurrences'][sid]['asset_id'] for sid in ids}
        pid = g.get('before_paragraph_id')
        target={'group':g,'assets':{aid:c['visual_assets'][aid].get('source_material') or c['visual_assets'][aid].get('content') for aid in assets}}
        return digest({'target': target,
            # Oral revisions invalidate semantic explanation proofs, not an
            # unchanged image/material/placement review. Those proofs have
            # their own SHA checks in resolve_explanation_bindings.
            'occurrences': {sid: {k:v for k,v in c['occurrences'][sid].items()
                                 if k!='explanation_binding'} for sid in ids},
            'assets': {aid: {k:v for k,v in c['visual_assets'][aid].items() if k!='manual_resolution'} for aid in assets}})

    def eligible(c, g, *, allow_pending=False):
        if g.get('hidden') or not g.get('before_paragraph_id'):
            return False
        if not g.get('member_ids') or g.get('slide_id') not in g['member_ids']:
            return False
        for sid in g['member_ids']:
            a = c['visual_assets'][c['occurrences'][sid]['asset_id']]
            material = a.get('source_material')
            if material:
                if (material.get('schema_version') != 'slide-source-material.v1'
                        or material.get('image_sha256') != a.get('image_sha256')
                        or (material.get('human_review') and not allow_pending and not valid_resolution(a))
                        or material.get('input_form') not in {'original_png', 'reviewed_markdown', 'original_png_with_reviewed_markdown'}):
                    return False
                if material['input_form'] != 'original_png':
                    from backend.pipeline.slide_change_pilot import object_sha
                    md = material.get('markdown') or {}
                    if (not md.get('reviewed') or object_sha(md['reviewed']) != md.get('reviewed_sha256')
                            or object_sha(md.get('draft')) != md.get('draft_sha256')
                            or object_sha(md.get('verified')) != md.get('verified_sha256')
                            or not isinstance(md.get('verified'), str)):
                        return False
                continue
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
    for imported_record in committed_slide_imports(store,item) if committed_imports is None else committed_imports:
        try:
            rev=imported_record['snapshot']
            c = rev['context']
            imported = {t.get('id') for t in rev.get('change_targets', []) if t.get('kind') in ('attach_visual_slides','preserve_visual_slides')}
            for g in c['groups']:
                if g['id'] in imported and eligible(c, g, allow_pending=True):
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
        unresolved_manual = review.get('decision') in ('question','pending')
        if unresolved_manual or review.get('sha256') == target:
            status = 'confirmed' if review.get('decision') == 'confirmed' else 'requires_review'
            reason = '人工已確認' if status == 'confirmed' else '人工標記待核／有疑問'
        else:
            try:
                if (eligible(context, g)
                        and signature(context, rows, g) in proven.get(g['id'], set())):
                    intact = True
                    for sid in g['member_ids']:
                        a = context['visual_assets'][context['occurrences'][sid]['asset_id']]
                        fields = [('image', 'image_sha256')]
                        if not a.get('source_material'):fields.append(('svg_path', 'svg_sha256'))
                        for field, sha in fields:
                            p = (store.root / a[field]).resolve()
                            if (not p.is_relative_to(folder.resolve()) or not p.is_file()
                                    or file_hash(p) != a[sha]):
                                intact = False
                    if intact:
                        status, reason = 'automatic', '原圖忠實度與匯入版面檢查通過，內容及閱讀位置未變'
                        if any(context['visual_assets'][context['occurrences'][sid]['asset_id']].get('source_material') for sid in g['member_ids']):
                            reason = '原始 PNG 與覆核材料版本相符，無需 SVG 或逐張人工確認'
                            if any(valid_resolution(context['visual_assets'][context['occurrences'][sid]['asset_id']]) for sid in g['member_ids']):
                                status,reason='confirmed','原圖關鍵疑點已人工裁決，來源與定位版本相符'
                        elif issues and punctuation_width_findings_only(issues):
                            reason = '僅全形／半形標點差異，依排版容差自動通過；原核對記錄保留'
            except (OSError, ValueError, KeyError, TypeError):
                pass
        statuses[g['id']] = {'status': status, 'sha256': target, 'reason': reason}
    return statuses
