"""Bounded explicit code-defect recovery, preserving the original plan and budget.

This is an engineering receipt, never a model verdict or permission to retry an
unknown dispatch. An operator must bind a concrete defect and regression result.
"""
import json
import os
import re
from pathlib import Path
from .runtime import file_sha, lock_held
from .store import key, Conflict


def receipts(out):
    found={1:out/'engineering-recovery.json'} if (out/'engineering-recovery.json').exists() else {}
    for path in out.glob('engineering-recovery-*.json'):
        match=re.fullmatch(r'engineering-recovery-([2-9]|[1-9][0-9]+)\.json',path.name)
        if not match:raise ValueError('Invalid engineering recovery history name')
        found[int(match[1])]=path
    if sorted(found)!=list(range(1,len(found)+1)):raise ValueError('Engineering recovery history has a gap')
    return [found[n] for n in sorted(found)]


def verify(payload, current):
    paths = receipts(Path(payload['out']))
    if not paths:
        raise ValueError('Pipeline implementation changed after planning; saved results preserved')
    receipt = json.loads(paths[-1].read_text())
    if (receipt['original_implementation'] != payload['config']['implementation']
            or receipt['corrected_implementation'] != current
            or receipt['payload_sha256'] != key(payload)):
        raise ValueError('Engineering recovery does not bind this exact plan and code')
    for name, sha in receipt['proof'].items():
        if file_sha(Path(payload['out']) / name) != sha:
            raise ValueError('Engineering recovery saved proof changed')
    if receipt.get('prior_receipts') != {p.name:file_sha(p) for p in paths[:-1]}:
        if paths[:-1] or receipt.get('prior_receipts'):
            raise ValueError('Engineering recovery history changed')


def reserve(store, batch, task_id, *, defect, validation, patch):
    """Record once; does not change task states, calls, config or resource caps."""
    if not defect.strip() or not validation.strip() or not patch.strip():
        raise ValueError('Concrete defect, validation and exact program delta required')
    from .gemini_plan import implementation
    with store.connection() as c:
        c.execute('SELECT id FROM media_ingest.batches WHERE id=%s FOR UPDATE', (batch,)).fetchone()
        task = c.execute('SELECT t.* FROM media_ingest.tasks t JOIN media_ingest.batch_tasks b ON b.task=t.id WHERE b.batch=%s AND t.id=%s', (batch, task_id)).fetchone()
        if not task or task['state'] != 'failed':
            raise Conflict('A saved failed task is required')
        unresolved=c.execute("SELECT * FROM media_ingest.calls WHERE batch=%s AND state<>'complete'", (batch,)).fetchall()
        for call in unresolved:
            try:
                from .timeout_recovery import verify_coverage
                verify_coverage(store,call,task['payload'])
            except (ValueError,KeyError,OSError):
                raise Conflict('Unresolved calls prevent engineering recovery') from None
        payload = task['payload']; out = Path(payload['out'])
        if lock_held(out / 'leases' / task_id):
            raise Conflict('Task worker is still live')
        # Bind the original saved request/answer tree, including empty replies.
        files = sorted(set(out.rglob('*.request.json')) | set(out.rglob('*.response.json')) |
                       set(out.glob('**/calls/*/request.json')) | set(out.glob('**/calls/*/response.json')) |
                       {p for p in (out/name for name in ('run.json','transcribe.json','flash.json','timing.json',
                           'speakers.json','repetitions.json','layout.json','media-receipt.json','alignment-input-recovery.json','alignment/editor_slide_bindings.before-input-recovery.json')) if p.exists()})
        if not files:
            raise Conflict('Saved source requests and answers required')
        previous=receipts(out)
        prior=[json.loads(p.read_text()) for p in previous]
        if any(r['batch']!=batch for r in prior):raise Conflict('Recovery workspace belongs to another original batch')
        # Three defects per original task, not three for a whole eleven-stage
        # pipeline. These reservations never add model calls or change budgets.
        ordinal=1+sum(r['failed_task']==task_id for r in prior)
        if ordinal>3:raise Conflict('Bounded engineering recovery reservations exhausted for this original task')
        if previous and json.loads(previous[-1].read_text())['corrected_implementation']==implementation():
            raise Conflict('This corrected implementation already has a recovery reservation')
        receipt = dict(schema_version='media-engineering-recovery.v1', batch=batch,
                       original_task_recovery_ordinal=ordinal,
                       failed_task=task_id, original_error=task['error'], defect=defect,
                       validation=validation, program_delta=patch,
                       original_implementation=payload['config']['implementation'],
                       corrected_implementation=implementation(), payload_sha256=key(payload),
                       prior_receipts={p.name:file_sha(p) for p in previous},
                       proof={str(p.relative_to(out)):file_sha(p) for p in files})
        path = out / ('engineering-recovery.json' if not previous else f'engineering-recovery-{len(previous)+1}.json')
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(receipt, f, ensure_ascii=False); f.flush(); os.fsync(f.fileno())
        return receipt
