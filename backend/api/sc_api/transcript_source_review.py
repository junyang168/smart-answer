"""Close old ASR model notices through ordinary human editing/proofreading."""
import copy
from datetime import datetime, timezone
from .transcript_review import digest

ASR_HOLDS = frozenset({'possible_omission', 'asr_coverage_unverified'})


def resolve_asr_notice(context, rows, actor, key, method, *, before_content_sha256=None):
    row = next((p for p in rows if str(p['index']) == key), None)
    timing = context.get('timing_quality') or {}
    holds = timing.get('source_holds') or {}
    hold = holds.get(key)
    binding = context.get('paragraph_bindings', {}).get(key)
    if (not row or row.get('type') in ('subtitle', 'comment') or not binding
            or not hold or hold.get('reason') not in ASR_HOLDS):
        return False
    if method not in ('human_text_edit', 'human_paragraph_review'):
        raise ValueError('ASR notices require an actual human edit or proofreading action')
    # Retain the original evidence and exact reviewed postimage in the journal.
    context.setdefault('source_hold_reviews', {}).setdefault(key, []).append({
        'decision': 'addressed_in_proofreading', 'method': method, 'actor': actor,
        'time': datetime.now(timezone.utc).isoformat(), 'hold': copy.deepcopy(hold),
        'content_sha256': digest({'text': row['text'], **binding}),
        'before_content_sha256': before_content_sha256,
        'source_video_sha256': context.get('source_video_sha256'),
        'source_record_sha256': context.get('source_record_sha256'),
        'start_ms': binding.get('start_ms'), 'end_ms': binding.get('end_ms'),
    })
    holds.pop(key)
    states = timing.setdefault('paragraph_states', {})
    states[key] = copy.deepcopy(hold.get('prior_paragraph_state') or states.get(key) or {})
    states[key]['status'] = 'qualified'
    if not holds and all(p.get('status') == 'qualified' for p in states.values()):
        timing['status'] = 'qualified'
    return True
