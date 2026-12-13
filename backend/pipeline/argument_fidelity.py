"""Part of each lecture's validation: does every sentence GPT wrote say only what he said?

The program already guarantees that each of his sentences lands once, that the
SourceFragments are his exact words and that every verse he quotes stays in the
argument. What it cannot see is whether a Claim, Evidence, Observation, Position
or Question **statement** written by GPT changed his judgement or added one he
did not make (mission: nothing added, nothing removed).

Each record is shown beside his own words (its SourceFragments). Two checkers
answer the same narrow question, as in the eval set:

- GPT judges every record, batched by group: ``faithful`` / ``changed`` / ``added``.
- Jev scores every record (a Noul: how likely the statement changed or added).

GPT decides; Jev never passes or fails a record alone (owner 2026-11-17). A record
GPT flags is a finding; a record Jev scores as likely changed while GPT calls it
faithful needs a look. Both go to the owner. Spoken teaching, not legal text:
wording, degree and order do not count, only whether a disputable judgement changed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

RULE = ('他是口語講課，這不是法律條文：措辭、語氣、詳略、次序不同都不算。'
        '只問一件事：這句話有沒有改變他的判斷（說成相反、說得比他確定或更廣、換了對象），'
        '或加上一個他沒有說的判斷、理由或結論。引述別人的看法時，照實寫成別人的看法也不算改變。')
# The reviewer's side of claim_unit_argument.SPEAKER_RULE (#889): the writer is told who is speaking,
# so the judge must count the same mistakes. Not in JEV_QUESTION, whose threshold was measured without it.
SPEAKER_CHECK = ('分清說話的人。以下都算 changed：把他念出的經文字面、聽眾的話、他轉述別人的話（他沒有明說同意）寫成他的判斷；'
                 '把他講自己的事寫成講所有人；把耶穌對某人說的話、或他用耶穌的口吻對經文中某人說的話寫成對所有人的教導（他沒有明說推及聽眾）；'
                 '把他明說錯誤、笑話或不可能的看法寫成中性的疑問或他的看法。'
                 '照實寫成經文說、聽眾說、別人說、耶穌對那人說，或他接過別人的話自己接著講下去而寫成他的判斷，都不算。')
INSTRUCTION = ('你核對另一個模型從講道逐字稿寫出的記錄。每個工作給出記錄的種類（kind）、它寫的一句話（statement），'
               '這條記錄所根據的他的原話（his_words），和同一段論證裡他前後的話（context）。'
               '判斷以 his_words 為主；statement 裡的話若在 context 裡他說過，不算添加。\n' + RULE + '\n' + SPEAKER_CHECK + '\n'
               'kind 為 Position 時，statement 寫的是別人的看法，本來就不是他的判斷，他反駁它也不寫進 statement：'
               '只問 statement 是否照實寫出了別人的看法，沒有說得比別人更多或不同。\n'
               '- faithful：沒有改變也沒有添加。\n- changed：改變了他的判斷。\n- added：加上了他沒有說的判斷、理由或結論。\n'
               'changed 和 added 都要在 detail 寫出是哪幾個字，並引他原話中對應的一句（沒有對應就寫「無」）。')
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['items'], 'properties': {'items': {
    'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
        'required': ['job_id', 'verdict', 'detail'], 'properties': {
            'job_id': {'type': 'string'}, 'verdict': {'type': 'string', 'enum': ['faithful', 'changed', 'added']},
            'detail': {'type': 'string'}}}}}}
JEV_QUESTION = ('`statement` 是另一個模型根據 `his_words` 寫的一句話，`kind` 是記錄種類，`context` 是同一段論證裡他前後的話；'
                'statement 裡的話若在 context 裡他說過，不算添加。kind 為 Position 時 statement 寫的是別人的看法，'
                '只問是否照實寫出別人的看法。' + RULE +
                '這句話改變了他的判斷，或加上了他沒有說的判斷的可能性有多大？')
LIKELY = 0.5   # a Jev score at or above this, against GPT's 'faithful', needs a look

# Prefilter (owner 2026-11-17: 「jev is used for prefilter and you are the final judge」), in the shape of
# the Jev cookbook's "Verifying LLM answers against their source": one positive step-by-step Noul with
# explicit true/false criteria; risk = 1 - supported; the threshold is measured on planted errors.
SUPPORTED = {
    'own': {'instructions': '照 his_words（及 context）一步步讀他的話，會得出 statement 所說的判斷嗎？'
                            '他是口語講課，措辭、詳略、次序不同都不算。',
            'criteria': {'true': 'statement 裡每個判斷（結論、理由、適用範圍、確定程度）他都說了，沒有說反',
                         'false': 'statement 至少有一個判斷他沒有說，或比他說的更廣、更確定，或與他說的相反'}},
    'others': {'instructions': 'statement 寫的是他轉述、要反駁的別人看法。照 his_words（及 context）一步步讀，'
                               '他轉述的別人看法就是 statement 寫的嗎？他是口語講課，措辭不同不算。',
               'criteria': {'true': '他轉述的別人看法就是 statement 寫的，沒有多也沒有不同',
                            'false': 'statement 寫的看法他沒有轉述，或與他轉述的不同、更多'}},
    'question': {'instructions': 'statement 是一個在講道中被提出的問題（他自己問，或會眾問）。照 his_words（及 context）讀，'
                                 '這個問題是這樣被問的嗎？他是口語講課，措辭不同不算。',
                 'criteria': {'true': '問題問的就是 statement 寫的，沒有多加前提，也沒有問別的',
                              'false': 'statement 的問題沒有被這樣問，或加了前提、換了對象、問的是另一件事'}},
}
FORM = {'Position': 'others', 'Question': 'question'}


def prefilter_question(kind):
    return {'Q0': {'type': 'noul', **SUPPORTED[FORM.get(kind, 'own')]}}


PREFILTER_RISK = 0.3  # 2026-11-17 calibration: 18/18 planted errors at or above it, 36/142 faithful records


def _sha256_json(obj) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def candidate_binding(candidate, rows) -> dict:
    """Compute canonical digests binding a prefilter/final report to an exact candidate and its check rows."""
    row_digest_input = [
        {
            'job_id': r['job_id'],
            'kind': r.get('kind', ''),
            'statement': r['statement'],
            'his_words': r.get('his_words', ''),
            'context': r.get('context', ''),
            'evidence': r.get('evidence', []),
        }
        for r in rows
    ]
    out = {'records_sha256': _sha256_json(row_digest_input)}
    if candidate is not None:
        out['candidate_sha256'] = _sha256_json(candidate)
    return out


def verify_prefilter_binding(pre, candidate, rows, *, count_key='records', check_by_kind=True):
    """Fail closed unless prefilter.json matches the exact current candidate, records, and look statements."""
    if not isinstance(pre, dict):
        raise ValueError('prefilter.json must be a JSON object')
    expected = candidate_binding(candidate, rows)
    if not pre.get('candidate_sha256') or pre.get('candidate_sha256') != expected.get('candidate_sha256'):
        raise ValueError('prefilter.json candidate_sha256 does not match the current candidate; re-run --prefilter')
    if not pre.get('records_sha256') or pre.get('records_sha256') != expected['records_sha256']:
        raise ValueError('prefilter.json records_sha256 does not match the current candidate records; re-run --prefilter')
    if pre.get(count_key) != len(rows):
        raise ValueError(f'prefilter.json {count_key} count ({pre.get(count_key)}) != current ({len(rows)}); re-run --prefilter')
    if check_by_kind:
        expected_kinds = {k: sum(r['kind'] == k for r in rows) for _, _, _, k in KINDS}
        if pre.get('by_kind') != expected_kinds:
            raise ValueError('prefilter.json by_kind does not match current candidate records; re-run --prefilter')
    by_id = {r['job_id']: r for r in rows}
    looks = pre.get('needs_look')
    if not isinstance(looks, list):
        raise ValueError('prefilter.json needs_look must be a list')
    wanted = set()
    for look in looks:
        lid = look.get('id')
        if lid not in by_id:
            raise ValueError(f'prefilter.json names record {lid!r} absent from the current candidate')
        if look.get('statement') != by_id[lid]['statement']:
            raise ValueError(f'prefilter.json statement for {lid!r} does not match the current candidate')
        wanted.add(lid)
    return [r for r in rows if r['job_id'] in wanted]


def prefilter_report(rows, risk, *, candidate=None):
    """Records at or above the measured risk go to Claude to judge against his words; Jev decides nothing."""
    looks = [{'id': r['job_id'], 'kind': r['kind'], 'statement': r['statement'], 'jev_risk': risk[r['job_id']]}
             for r in rows if risk[r['job_id']] >= PREFILTER_RISK]
    return {**candidate_binding(candidate, rows),
            'records': len(rows), 'findings': [], 'needs_look': sorted(looks, key=lambda x: -x['jev_risk']),
            'threshold': PREFILTER_RISK, 'by_kind': {k: sum(r['kind'] == k for r in rows) for _, _, _, k in KINDS},
            'judge': 'Claude reads each look against his words; owner rules on what Claude finds changed'}


DEFAULT_GEMINI_REVIEW_MODEL = 'gemini-4-neon-high'
DEFAULT_CLAUDE_REVIEW_MODEL = 'claude-opus-5-5'
JUDGE_MODEL = DEFAULT_GEMINI_REVIEW_MODEL
JUDGE_BATCH = 8  # records per call; his words run to 8,000 characters each


def build_review_client(model: str = JUDGE_MODEL, *, claude_reasoning_effort: str = 'high'):
    """Build a subscription-only reviewer client for argument-layer verification.

    Supported values:
      - ``gemini-*`` (default ``gemini-4-neon-high``) -> ``AgySubscriptionClient`` (agy CLI subscription)
      - ``claude-*`` (e.g. ``claude-opus-5-5``) -> ``ClaudeSubscriptionClient`` (claude CLI subscription)
      - ``failover`` -> ``FailoverJudgeClient`` (Gemini 4 Neon first, switching to Claude Opus on quota)
    """
    selected = (model or JUDGE_MODEL).strip()
    if selected.lower() == 'failover':
        from backend.pipeline.agy_subscription_client import AgySubscriptionClient
        from backend.pipeline.claude_subscription_client import ClaudeSubscriptionClient
        from backend.pipeline.failover_judge_client import FailoverJudgeClient

        return FailoverJudgeClient([
            ('gemini', AgySubscriptionClient(model=DEFAULT_GEMINI_REVIEW_MODEL)),
            ('opus', ClaudeSubscriptionClient(model=DEFAULT_CLAUDE_REVIEW_MODEL, reasoning_effort=claude_reasoning_effort)),
        ])
    if selected.startswith('gemini-'):
        from backend.pipeline.agy_subscription_client import AgySubscriptionClient

        return AgySubscriptionClient(model=selected)
    if selected.startswith('claude-'):
        from backend.pipeline.claude_subscription_client import ClaudeSubscriptionClient

        return ClaudeSubscriptionClient(model=selected, reasoning_effort=claude_reasoning_effort)
    raise ValueError(
        f"Unsupported subscription review model: {selected!r} (expected gemini-*, claude-*, or failover)"
    )


def review_client_label(model: str = JUDGE_MODEL, *, backend: str | None = None) -> tuple[str, str]:
    """Return ``(short_name, channel_description)`` matching the actual subscription reviewer."""
    selected = (model or JUDGE_MODEL).strip()
    if backend == 'failover_subscription':
        return ('Gemini/Claude failover', f'{selected} through failover subscription (agy/claude CLI)')
    if backend == 'agy_subscription' or selected.startswith('gemini-'):
        return ('Gemini', f'{selected} through the agy CLI (subscription)')
    return ('Claude', f'{selected} through the claude CLI (subscription)')


def judge_jobs(rows):
    """The judge's jobs: his words and context as the prefilter saw them, plus the related-range words (if any)
    appended to the context, which the instruction already tells the judge to count as his."""
    jobs = []
    for r in rows:
        job = {k: r[k] for k in ('job_id', 'kind', 'statement', 'his_words', 'context')}
        if r.get('related_context'):
            job['context'] = job['context'] + '\n' + r['related_context']
        jobs.append(job)
    return jobs


def judge(rows, root, client, *, candidate=None):
    """Claude's verdict on each record Jev flagged, against his words (owner 2026-11-17: Claude is the final judge).

    Same question as the GPT check. Each batch's request and raw answer are kept under
    ``root/claude/<request sha>``, and a successful call is replayed rather than repeated.
    """
    import hashlib
    from backend.pipeline.argument_source import native_slide_request
    slides, paths = native_slide_request(candidate or {}, Path(root))
    decided = {}
    for start in range(0, len(rows), JUDGE_BATCH):
        jobs = judge_jobs(rows[start:start + JUDGE_BATCH])
        payload = {'jobs': jobs}
        if slides:
            payload['slide_sources'] = slides
        user = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        prompt = INSTRUCTION
        if slides:
            prompt += "\n投影片來源獨立標記。圖像附件依 attachment_index 對照，投影片文字不作口述。"
        key = hashlib.sha256((prompt + user + client.model).encode()).hexdigest()
        directory = Path(root) / 'claude' / key
        directory.mkdir(parents=True, exist_ok=True)
        client.call_artifacts = directory / 'transport'
        reply = client.generate_json(prompt, user, SCHEMA, **({"image_paths": paths} if paths else {}))
        asked = {j['job_id'] for j in jobs}
        answered = {i['job_id']: i for i in reply['items'] if i['job_id'] in asked}
        missing = sorted(asked - set(answered))
        if missing:
            missing_payload = {'jobs': [j for j in jobs if j['job_id'] in missing]}
            if slides:
                missing_payload['slide_sources'] = slides
            client.call_artifacts = directory / 'transport-missing'
            retry_reply = client.generate_json(
                prompt + "\n只回答以下遺漏的 job_id；每個都必須給出裁決。",
                json.dumps(missing_payload, ensure_ascii=False, sort_keys=True),
                SCHEMA,
                **({"image_paths": paths} if paths else {}),
            )
            for item in retry_reply.get('items', []):
                if item['job_id'] in asked and item['job_id'] not in answered:
                    answered[item['job_id']] = item
            reply['items'] = [answered[j['job_id']] for j in jobs if j['job_id'] in answered]
        if set(answered) != asked:
            raise ValueError(f'Claude left {sorted(asked - set(answered))} unanswered')
        (directory / 'reply.json').write_text(json.dumps(reply, ensure_ascii=False, indent=1))
        decided.update(answered)
    return decided


def judged_report(pre, rows, decided, *, model=JUDGE_MODEL, backend=None, day=None):
    """The prefilter report with the judge's verdicts: faithful looks are ruled; changed or added go to the owner.

    A finding has no ``ruling``, so ``argument_instance_load`` refuses the lecture until the owner rules on it
    (owner 2026-11-20: 「出問題的轉人工」).
    """
    from datetime import date
    day = day or date.today().isoformat()
    short_name, channel = review_client_label(model, backend=backend)
    by_id = {r['job_id']: r for r in rows}
    looks, findings = [], []
    for look in pre['needs_look']:
        g = decided[look['id']]
        if g['verdict'] == 'faithful':
            looks.append(look | {'ruling': f"{short_name} {day} ({model}, program; final judge per owner): faithful. {g['detail']}".rstrip()})
        else:
            findings.append(look | {'verdict': g['verdict'], 'detail': g['detail'], 'his_words': by_id[look['id']]['his_words']})
    return pre | {'findings': findings, 'needs_look': looks,
                  'judged_by': f'{channel}, program `argument_fidelity --judge`; '
                               'owner 2026-11-17 「jev is used for prefilter and you are the final judge」',
                  'judge': 'faithful looks are ruled by the program; changed or added findings wait for the owner'}


def prefilter(rows, root, ports):
    """Jev's risk for each record: 1 - P(his words lead to the statement)."""
    from backend.pipeline import claim_flash_common as f
    out = {}
    for r in rows:
        state = {'statement': r['statement'], 'his_words': r['his_words'], 'context': r['context']}
        if r.get('requires_visual_judge'):
            out[r['job_id']] = 1.0
            continue
        out[r['job_id']] = round(1 - f.jev(Path(root) / 'jev', ports, state, prefilter_question(r['kind']))['Q0'], 3)
    return out
KINDS = (('claims', 'claim_id', 'title', 'Claim'), ('evidence_steps', 'evidence_step_id', 'statement', 'Evidence'),
         ('observations', 'observation_id', 'statement', 'Observation'),
         ('position_nodes', 'position_id', 'title', 'Position'), ('questions', 'question_id', 'text', 'Question'))
GROUP = __import__('re').compile(r'-P\d+-')
MAX_WORDS = 4000  # characters of his words per record; a Claim's whole argument rarely needs more


UNIT_KIND_MAP = {
    'claim': 'Claim',
    'evidence': 'Evidence',
    'observation': 'Observation',
    'example': 'Evidence',
    'position': 'Position',
    'question': 'Question',
}


RELATED_CAP = 8000  # characters of related-range words added for the judge, past the window it already has


def related_positions(candidate, claim_id):
    """Sentence positions of the passages a Claim cited as ``related_ranges``, in order.

    The ranges are keys of the passages the writing step was shown (``R`` plus the passage's first sentence
    position), so they are rebuilt exactly as ``claim_unit_argument.group_passages`` built them."""
    from types import SimpleNamespace
    from backend.pipeline import claim_unit_argument as unit_arg
    from backend.pipeline import claim_creation_flash as creation
    claim = (candidate.get('claims') or {}).get(claim_id)
    if not claim or not claim.get('related_ranges') or claim.get('group') is None:
        return []
    context = SimpleNamespace(reading=SimpleNamespace(sentences=candidate['sentences']),
                              plan={'runs': candidate['group_runs']})
    passages = unit_arg.group_passages(context).get(claim['group'], [])
    by_key = {p['key']: p for p in passages}
    keys = creation.ranges(claim['related_ranges'], [p['key'] for p in passages])
    return [pos for key in keys for pos in by_key[key]['positions']]


def _unit_argument_records(candidate):
    """Adapt #845 unit_argument_candidate_v1 nodes into fidelity-check rows.

    A node's ``his_words`` puts its own anchor sentences first (tagged by speaker/node
    role). For Claims, direct incoming edge/source sentences follow with explicit
    ``[關聯邊 <relation>｜<role>]`` tags—in particular marking ``refutes`` / ``position``
    lines as ``[被反駁的他方立場]`` so a judge never mistakes an opponent's wording
    for the speaker's own Claim.
    """
    sents = candidate['sentences']
    nodes = candidate['nodes']
    edges = candidate.get('edges') or []
    by_para, para_order = {}, []
    for s in sents:
        k = (s['source_id'], s['paragraph'])
        if k not in by_para:
            by_para[k] = ''
            para_order.append(k)
        by_para[k] += s['text']
    para_idx = {k: i for i, k in enumerate(para_order)}

    # Collect direct incoming edges per destination node, preserving relation and source kind
    incoming_by_dst: dict[str, list[dict]] = {}
    for e in edges:
        dst = e.get('to_id')
        if dst and dst in nodes:
            incoming_by_dst.setdefault(dst, []).append(e)

    has_png = any(s['input_form'] == 'original_png' for s in candidate.get('native_slide_sources', []))
    out = []
    for nid, node in nodes.items():
        at_positions = sorted(node['at'])
        if not at_positions:
            raise ValueError(f'{nid}: no sentence positions to check it against')
        own_set = set(at_positions)
        own_tag = '被轉述／反駁的他方立場' if node['kind'] == 'position' else '本節點結論原話' if node['kind'] == 'claim' else '本節點原話'
        word_lines = [f'[{("投影片來源" if sents[i - 1].get("native_slide") else own_tag)}] {sents[i - 1]["text"]}'
                      for i in at_positions]
        if node['kind'] == 'claim':
            seen_behind: set[tuple[str, int]] = set()
            for e in incoming_by_dst.get(nid, []):
                rel = e.get('relation', 'supports')
                src = nodes.get(e.get('from_id') or '')
                src_kind = src.get('kind', '') if src else ''
                is_opposing = (rel == 'refutes') or (src_kind == 'position')
                role_label = '被反駁的他方立場，非本Claim主張' if is_opposing else UNIT_KIND_MAP.get(src_kind, src_kind or '關聯')
                tag = f'關聯邊 {rel}｜{role_label}'
                positions = sorted({p for p in (*(e.get('at') or ()), *(src.get('at') or () if src else ())) if p not in own_set})
                for p in positions:
                    key = (tag, p)
                    if key in seen_behind:
                        continue
                    seen_behind.add(key)
                    word_lines.append(f'[{tag}] {sents[p - 1]["text"]}')
        words = '\n'.join(word_lines)
        touched = sorted({para_idx[(sents[i - 1]['source_id'], sents[i - 1]['paragraph'])] for i in at_positions})
        ctx_indices = {j for pi in touched for j in range(max(0, pi - 3), min(len(para_order), pi + 4))}
        ordered_ctx = sorted(ctx_indices)
        para_chunks = [by_para[para_order[j]] for j in ordered_ctx]
        near = '\n'.join(para_chunks)
        if len(near) > MAX_WORDS:
            # Center the window around the node's own sentence(s) so long preceding
            # paragraphs never push the node's own paragraph past MAX_WORDS (#986).
            first_anchor = sents[at_positions[0] - 1]['text']
            last_anchor = sents[at_positions[-1] - 1]['text']
            pos_start = near.find(first_anchor)
            pos_end = near.rfind(last_anchor)
            if pos_start != -1:
                span_end = (pos_end + len(last_anchor)) if pos_end != -1 else (pos_start + len(first_anchor))
                center = (pos_start + span_end) // 2
                half = MAX_WORDS // 2
                w_start = max(0, min(center - half, len(near) - MAX_WORDS))
                w_end = min(len(near), w_start + MAX_WORDS)
                prefix = '……' if w_start > 0 else ''
                suffix = '……' if w_end < len(near) else ''
                context_text = prefix + near[w_start:w_end] + suffix
            else:
                context_text = near[:MAX_WORDS] + '……'
        else:
            context_text = near
        # What the writing step was told to use but the judge was not shown: the Claim's related ranges outside the
        # paragraphs already in ``context`` (#913: 「希臘文只有這兩個字」 sat 14 paragraphs from its Claim). Kept apart
        # from his_words and context so the prefilter and the record binding see exactly what they always saw.
        shown = {para_order[j] for j in ctx_indices}
        extra, used = [], 0
        for pos in related_positions(candidate, nid) if node['kind'] == 'claim' else []:
            row = sents[pos - 1]
            if pos in own_set or (row['source_id'], row['paragraph']) in shown:
                continue
            line = f'[相關範圍：寫這條Claim時引用他的其他位置] {row["text"]}'
            if used + len(line) > RELATED_CAP:
                extra.append('……（相關範圍的原話只列到這裡）')
                break
            extra.append(line)
            used += len(line)
        out.append({'job_id': nid, 'kind': UNIT_KIND_MAP.get(node['kind'], node['kind']),
                    'related_context': '\n'.join(extra),
                    'statement': node['statement'],
                    'his_words': words if len(words) <= MAX_WORDS else words[:MAX_WORDS] + '……',
                    'context': context_text,
                    'group': 'unit', **({'requires_visual_judge': True} if has_png else {})})
    return out


def records(candidate):
    """Every statement GPT wrote, with his words from its SourceFragments, in source order."""
    if candidate.get('version') == 'unit_argument_candidate_v1' and 'nodes' in candidate and 'sentences' in candidate:
        return _unit_argument_records(candidate)
    text = {f['fragment_id']: f['verbatim_excerpt'] for f in candidate['source_fragments']}
    out = []
    for kind, key, field, label in KINDS:
        for r in candidate[kind]:
            # A Claim's own words first: past MAX_WORDS a long story would otherwise push out the
            # sentence where he states it (lecture 3 CL0007: 「理性的根基……做我們信仰根基非常的重要」).
            own, behind = [], []
            for occ in r.get('occurrences', []):
                for a in occ.get('anchors', []):
                    if a.get('source_fragment_id'):
                        (behind if a.get('evidence_id') or a.get('observation_id') else own).append(a['source_fragment_id'])
            ids = own + list(r.get('source_fragment_ids') or []) + behind
            ids = list(dict.fromkeys(i for i in ids if i in text))
            if not ids:
                raise ValueError(f'{r[key]}: no SourceFragment to check it against')
            words = '\n'.join(text[i] for i in ids)
            # The rest of the same argument group: a Claim or a step may state what he said a few sentences away.
            groups = {m.group(0) for i in ids for m in [GROUP.search(i)] if m}
            near = '\n'.join(t for fid, t in text.items() if fid not in ids and any(g in fid for g in groups))
            out.append({'job_id': r[key], 'kind': label, 'statement': r[field],
                        'his_words': words if len(words) <= MAX_WORDS else words[:MAX_WORDS] + '……',
                        'context': near if len(near) <= MAX_WORDS else near[:MAX_WORDS] + '……',
                        'group': r[key].rsplit('-', 2)[-2] if '-P' in r[key] else 'claims'})
    return out


def check(candidate, root, ports, *, jev=True, only=None):
    from backend.pipeline import claim_flash_common as f
    rows = [r for r in records(candidate) if only is None or r['job_id'] in only]
    decided = {}
    for batch, reply in f.gpt(Path(root) / 'gpt', ports, 'statement_fidelity_check',
                              [{k: r[k] for k in ('job_id', 'kind', 'statement', 'his_words', 'context')} for r in rows],
                              SCHEMA, INSTRUCTION, semantic_review=False):
        asked = {j['job_id'] for j in batch}
        decided.update({i['job_id']: i for i in reply['items'] if i['job_id'] in asked})
        if not asked <= set(decided):
            raise ValueError('fidelity check left a record unanswered')
    scores = {}
    if jev:
        for r in rows:
            scores[r['job_id']] = f.jev(Path(root) / 'jev', ports, {'kind': r['kind'], 'statement': r['statement'],
                                                                     'his_words': r['his_words'], 'context': r['context']},
                                        {'Q0': {'type': 'noul', 'instructions': JEV_QUESTION}})['Q0']
    return report(rows, decided, scores)


def report(rows, decided, scores):
    findings, looks = [], []
    for r in rows:
        g = decided[r['job_id']]
        row = {'id': r['job_id'], 'kind': r['kind'], 'statement': r['statement'], 'verdict': g['verdict'],
               'detail': g['detail'], 'jev': scores.get(r['job_id'])}
        if g['verdict'] != 'faithful':
            findings.append(row)
        elif row['jev'] is not None and row['jev'] >= LIKELY:
            looks.append(row)
    return {'records': len(rows), 'findings': findings, 'needs_look': looks,
            'by_kind': {k: sum(r['kind'] == k for r in rows) for _, _, _, k in KINDS}}


def usage(root):
    """Token totals from every call's saved receipt: GPT (codex --json) and Jev."""
    import re
    totals = {'gpt_calls': 0, 'gpt_missing': 0, 'gpt_input': 0, 'gpt_cached_input': 0, 'gpt_output': 0, 'gpt_reasoning': 0,
              'jev_calls': 0, 'jev_input': 0, 'jev_output': 0}
    for f in Path(root).rglob('provider.json'):
        u = json.loads(f.read_text()).get('usage')
        totals['gpt_calls'] += 1
        if not u:
            totals['gpt_missing'] += 1
            continue
        totals['gpt_input'] += u.get('input_tokens', 0)
        totals['gpt_cached_input'] += u.get('cached_input_tokens', 0)
        totals['gpt_output'] += u.get('output_tokens', 0)
        totals['gpt_reasoning'] += u.get('reasoning_output_tokens', 0)
    for f in Path(root).rglob('jev/*/response.json'):
        s = f.read_text()
        totals['jev_calls'] += 1
        totals['jev_input'] += sum(map(int, re.findall(r'"input_tokens": (\d+)', s)))
        totals['jev_output'] += sum(map(int, re.findall(r'"output_tokens": (\d+)', s)))
    return totals


def run_judge(candidate, out_dir, client, *, day=None):
    """Verify prefilter.json matches the exact current candidate before judging and writing fidelity-final.json."""
    out = Path(out_dir)
    final = out / 'fidelity-final.json'
    if final.exists():
        raise SystemExit(f'{final} exists; it may hold owner rulings')
    pre = json.loads((out / 'prefilter.json').read_text())
    all_rows = records(candidate)
    try:
        rows = verify_prefilter_binding(pre, candidate, all_rows, count_key='records', check_by_kind=True)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    decided = judge(rows, out, client, candidate=candidate) if rows else {}
    result = judged_report(pre, all_rows, decided, model=client.model, backend=getattr(client, 'backend', None), day=day)
    final.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    return result


def main():
    from dotenv import load_dotenv
    from backend.pipeline.codex_subscription_client import CodexSubscriptionClient
    from backend.pipeline.evidence_refresh import Models
    p = argparse.ArgumentParser(description='Check every statement GPT wrote against his words')
    p.add_argument('--candidate', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--count', action='store_true', help='only count the records and the calls; no model call')
    p.add_argument('--no-jev', action='store_true')
    p.add_argument('--prefilter', action='store_true', help='Jev prefilter only (owner 2026-11-17); judge checks the looks')
    p.add_argument('--recheck', help='an earlier fidelity.json: re-ask only its findings and looks; the rest passed a stricter check')
    p.add_argument('--judge', action='store_true',
                   help="after --prefilter: judge its looks; writes fidelity-final.json, findings left for the owner")
    p.add_argument('--review-model', default=JUDGE_MODEL,
                   help='Subscription reviewer for --judge (gemini-4-neon-high, claude-opus-5-5, or failover)')
    a = p.parse_args()
    load_dotenv('.env')
    candidate = json.loads(Path(a.candidate).read_text())
    if a.judge:
        client = build_review_client(a.review_model, claude_reasoning_effort='high')
        result = run_judge(candidate, a.out, client)
        print(json.dumps({'looks': len(result['needs_look']) + len(result['findings']),
                          'faithful': len(result['needs_look']),
                          'to_owner': [f['id'] for f in result['findings']]}, ensure_ascii=False))
        return
    if a.count:
        rows = records(candidate)
        print(json.dumps({'records': len(rows), 'his_words_chars': sum(len(r['his_words']) for r in rows),
                          'jev_calls': 0 if a.no_jev else len(rows)}, ensure_ascii=False))
        return
    client = CodexSubscriptionClient(model='gpt-6.1-sol', reasoning_effort='medium', max_output_tokens=16000)
    client.capture_usage_events = True  # codex --json reports token usage
    ports = Models(client, Path(a.out))
    if a.prefilter:
        rows = records(candidate)
        result = prefilter_report(rows, prefilter(rows, a.out, ports), candidate=candidate)
        result['usage'] = usage(a.out)
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / 'prefilter.json').write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(json.dumps({k: result[k] for k in ('records', 'threshold')} | {'needs_look': len(result['needs_look'])}))
        return
    only = None
    if a.recheck:
        earlier = json.loads(Path(a.recheck).read_text())
        only = {f['id'] for f in earlier['findings'] + earlier['needs_look']}
    result = check(candidate, a.out, ports, jev=not a.no_jev, only=only)
    result['usage'] = usage(a.out)
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (Path(a.out) / ('fidelity-recheck.json' if a.recheck else 'fidelity.json')).write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
