"""Deterministic recovery of labels inserted for professor window-ID changes.

No speech is generated or reassigned. Only owned Markdown prefixes are removed;
the immutable source turns, human edits, timing, holds and assets are retained.
"""
import copy
import re
from pathlib import Path

from backend.api.sc_api.transcript_review import ReviewStore, ReviewError, digest, file_hash, read
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings, text_sha, explanation_members, renew_explanation
from backend.pipeline.source_projection import spoken_source_rows
from backend.pipeline.slide_change_pilot import object_sha, save_json

POLICY = 'professor-window-label-cleanup.v1'
PREFIX = re.compile(r'(?m)(^|\n\n)\*\*教授\*\*：')


def clean_text(current, source):
    """Require the old renderer's complete, known-professor-only source proof."""
    turns = source.get('speaker_turns') or []
    if len(turns) < 2 or any(t.get('role') != 'professor' for t in turns):
        return current
    legacy = '\n\n'.join('**教授**：' + t['text'] for t in turns)
    if source.get('text') != legacy or len(PREFIX.findall(legacy)) != len(turns):
        return current
    # A new participant label or a changed label structure is not this defect.
    if len(PREFIX.findall(current)) != len(turns) or re.search(r'\*\*(?:聽眾|听众|說話者未明)\*\*', current):
        return current
    return PREFIX.sub(lambda m: m[1], current)


def changes_for(rows, context, record):
    sources = {str(p['index']): p for p in record.get('layout', {}).get('paragraphs', [])}
    result = []
    for row in rows:
        pid = str(row['index'])
        if 'p:' + pid in context.get('reviews', {}):
            continue  # A confirmed/questioned human postimage is protected.
        source_id = context['paragraph_bindings'].get(pid, {}).get('source_paragraph_id')
        source = sources.get(str(source_id))
        if source is None:
            continue
        after = clean_text(row['text'], source)
        if after != row['text']:
            result.append({'paragraph_id': pid, 'before': row['text'], 'after': after})
    return result


def prepare(root, item, actor, expected_version, out):
    store = ReviewStore(Path(root))
    with store.lock(item):
        _, meta = store.meta(item)
        store.require(actor, item, write=True, epoch=meta.get('assignment_epoch'))
        rows, context = store.load(item)
        store.version(rows, context, expected_version)
        record_path = store.folder(item) / 'source-record.json'
        record = read(record_path, {})
        changes = changes_for(rows, context, record)
        bindings = resolve_explanation_bindings(item, rows, context, committed_slide_imports(store, item))
        changed = {v['paragraph_id'] for v in changes}
        affected = [g for g in context['groups'] if g.get('before_paragraph_id') in changed
                    or any(bindings.get(s, {}).get('paragraph_id') in changed for s in g['member_ids'])]
        statuses = store.slide_review_status(item, rows, context)
        plan = {'policy': POLICY, 'root': str(store.root.resolve()), 'item': item, 'actor': actor,
                'version': expected_version, 'epoch': meta.get('assignment_epoch'),
                'metadata_sha256': digest(meta), 'rows_sha256': digest(rows),
                'context_sha256': digest(context), 'source_record_sha256': file_hash(record_path),
                'changes': changes, 'prior_bindings': bindings,
                'preserved_groups': sorted(g['id'] for g in affected if statuses[g['id']]['status'] != 'requires_review'),
                'explanation_groups': sorted(g['id'] for g in affected)}
        plan['operation_id'] = 'speaker-label-cleanup-' + object_sha(plan)[:24]
        out = Path(out); out.mkdir(parents=True, exist_ok=True)
        if (out / 'plan.json').exists() and read(out / 'plan.json') != plan:
            raise ValueError('Cleanup directory belongs to another source version')
        save_json(out / 'plan.json', plan)
        return plan


def postimage(rows, context, plan):
    rows, context = copy.deepcopy(rows), copy.deepcopy(context)
    changed = {v['paragraph_id']: v for v in plan['changes']}
    for row in rows:
        change = changed.get(str(row['index']))
        if change:
            if row['text'] != change['before']:
                raise ValueError('Speaker-label source drift')
            row['text'] = change['after']
    visible = {str(p['index']): p for p in spoken_source_rows(rows)}
    for sid, old in plan['prior_bindings'].items():
        if not any(e['paragraph_id'] in changed for e in explanation_members(old)):
            continue
        context['occurrences'][sid]['explanation_binding'] = renew_explanation(old,
            {pid: text_sha(visible[pid]['text']) for pid in changed},lambda before,after: {
                'basis': 'deterministic_speaker_label_normalization', 'certificate_sha256': object_sha(plan),
                'prior_binding_sha256': object_sha(before), 'postimage_sha256': after['text_sha256']})
    # Retain every actual issue/verdict/hold; only renew an exact text anchor.
    before_visible = {str(p['index']): p for p in spoken_source_rows(
        [{**r, 'text': changed[str(r['index'])]['before']} if str(r['index']) in changed else r for r in rows])}
    for issue in (context.get('transcript_refinement') or {}).get('issues', []):
        pid = issue['paragraph_id']
        if pid in changed and issue.get('text_sha256') == text_sha(before_visible[pid]['text']):
            issue['text_sha256'] = text_sha(visible[pid]['text'])
    if context.get('speaker_label_cleanup'):
        context.setdefault('speaker_label_cleanup_history', []).append(copy.deepcopy(context['speaker_label_cleanup']))
    context['speaker_label_cleanup'] = {'policy': POLICY, 'operation_id': plan['operation_id'],
        'certificate_sha256': object_sha(plan), 'changed_paragraph_ids': list(changed),
        'source_handoff': {'status': 'pending_consumers', 'changes': [
            {'paragraph_id': pid, 'old_visible_sha256': text_sha(before_visible[pid]['text']),
             'new_visible_sha256': text_sha(visible[pid]['text'])} for pid in changed]},
        'model_calls': 0, 'human_approval': False}
    return rows, context


def apply(plan):
    store = ReviewStore(Path(plan['root'])); item = plan['item']; actor = plan['actor']
    changed = {c['paragraph_id'] for c in plan['changes']}
    request = {'version': plan['version'], 'certificate_sha256': object_sha(plan),
               'operations': [{'kind': 'normalize_speaker_labels', 'id': p} for p in sorted(changed)]
                   + [{'kind': 'preserve_visual_slides', 'id': g} for g in plan['preserved_groups']]
                   + [{'kind': 'preserve_slide_explanations', 'id': g} for g in plan['explanation_groups']]}
    with store.lock(item):
        store.require(actor, item, write=True, epoch=plan['epoch'])
        prior = store.receipt(item, plan['operation_id'], actor, request)
        if prior:
            store.version(*store.load(item), prior['version'])
            return prior
        rows, context = store.load(item); store.version(rows, context, plan['version'])
        if digest(store.meta(item)[1]) != plan['metadata_sha256']:
            raise ReviewError(409, '講道認領資料已改變')
        source = store.folder(item) / 'source-record.json'
        if (file_hash(source) != plan['source_record_sha256'] or digest(rows) != plan['rows_sha256']
                or digest(context) != plan['context_sha256']
                or changes_for(rows, context, read(source, {})) != plan['changes']):
            raise ValueError('Speaker-label recovery source changed')
        if not changed:
            return {'version': plan['version'], 'revision': context['revision'], 'changed': 0}
        bindings = resolve_explanation_bindings(item, rows, context, committed_slide_imports(store, item))
        if bindings != plan['prior_bindings']:
            raise ValueError('Speaker-label recovery explanation proof changed')
        newrows, newcontext = postimage(rows, context, plan)
        return store.commit(item, actor, plan['operation_id'], request, newrows, newcontext,
            'normalize_speaker_labels', extra={store.folder(item) / 'corrections' / (plan['operation_id'] + '.json'): plan})


def valid_committed_revision(store, item, revision):
    try:
        plan = read(store.folder(item) / 'corrections' / (revision['operation_id'] + '.json'))
        if (not plan or plan['policy'] != POLICY or plan['item'] != item
                or plan['operation_id'] != revision['operation_id'] or plan['actor'] != revision['actor']):
            return False
        state = revision['context']['speaker_label_cleanup']
        if state['certificate_sha256'] != object_sha(plan):
            return False
        number = revision['revision'] - 1
        parent = store.folder(item) / 'revisions' / f'{number:08}.json' if number else store.folder(item) / 'legacy-baseline.json'
        if file_hash(parent) != revision['parent_revision_sha256']:
            return False
        before = read(parent)
        rows, context = before['script'], before['context']
        source = store.folder(item) / 'source-record.json'
        if (digest(rows) != plan['rows_sha256'] or digest(context) != plan['context_sha256']
                or revision['before_context_sha256'] != plan['context_sha256']
                or file_hash(source) != plan['source_record_sha256']
                or changes_for(rows, context, read(source, {})) != plan['changes']):
            return False
        expected_rows, expected_context = postimage(rows, context, plan)
        expected_context['revision'] += 1
        expected_context['script_sha256'] = digest(expected_rows)
        return expected_rows == revision['script'] and expected_context == revision['context']
    except (KeyError, TypeError, ValueError, OSError):
        return False


def main():
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--item', required=True)
    parser.add_argument('--actor', required=True)
    parser.add_argument('--expected-version', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    saved = args.out / 'plan.json'
    if saved.exists():
        plan = read(saved)
        if (plan['root'], plan['item'], plan['actor'], plan['version']) != (
                str(args.root.resolve()), args.item, args.actor, args.expected_version):
            raise ValueError('Recovery directory belongs to another input')
    else:
        plan = prepare(args.root, args.item, args.actor, args.expected_version, args.out)
    result = apply(plan) if args.apply else {'changes': plan['changes'], 'operation_id': plan['operation_id']}
    if args.apply:
        save_json(args.out / 'receipt.json', result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
