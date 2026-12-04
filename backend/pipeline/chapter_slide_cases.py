"""負責人指出過的投影片問題，存成案例，每次生成都查（負責人 2026-11-16：「你似乎把以前的問題都忘了」）。

案例在 chapter_slide_cases.json，按講次列出。每條是一個程序判得準的條件：
- point：他講到 at 那一句時，畫面最新的要點要符合 pattern；
- required_point：包含來源句的投影片必須有相應內容要點，時間另行核對；
- not_before：符合 pattern 的要點不可在 at 之前出現；
- one_slide：from 到 to 要在同一張投影片上；
- branch_start：論證層一支論證開始的那一句（at）起 15 秒內，畫面要換張或出現新要點；
- note：講到 at 時，這一張要把 span 標在所列的各節上；
- no_title：沒有一張的標題符合 pattern。
查不過的會和其他程序核對一起退回模型。負責人指出新問題時，先在這裡加一條，再修。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CASES = Path(__file__).with_name("chapter_slide_cases.json")


def _contradicts_hard_boundary(case: dict[str, Any], context: dict | None) -> bool:
    """An argument-implied one_slide rule cannot cross a recording boundary or diagram span boundary."""
    if case.get("owner") != "argument" or case.get("kind") != "one_slide" or not context:
        return False
    start, end = case.get("from"), case.get("to")
    if not start or not end:
        return False
    for boundary in context.get("recording_boundaries") or []:
        if start < boundary <= end:
            return True
    for span in context.get("diagram_spans") or []:
        first, last = span.get("first"), span.get("last")
        if first and start < first <= end:
            return True
        if last and start <= last < end:
            return True
    return False


def cases_for(lecture: str, path: Path = CASES, context: dict | None = None) -> list[dict[str, Any]]:
    """The owner's cases for a lecture, plus those a series unit's argument implies (#921).

    A unit argument records each item of a list he announces as its own node; the slide
    adapter turns such a list into a one_slide case, so the items stay where he announced them."""
    cases = json.loads(path.read_text(encoding="utf-8"))["lectures"].get(lecture, [])
    arg_cases = [c for c in ((context or {}).get("argument_cases") or [])
                 if not _contradicts_hard_boundary(c, context)]
    return cases + arg_cases


def diagrams_for_lecture(lecture: str, path: Path = CASES) -> list[dict[str, str]]:
    return json.loads(path.read_text(encoding="utf-8")).get("diagrams", {}).get(lecture, [])


def _on_screen(slides: list[dict], sentence: str) -> dict | None:
    return next((s for s in reversed(slides) if s["first"] <= sentence), None)


def resolve_cases(cases, source_sentences, *, partial=False):
    """Resolve text-bound owner requirements without silently trusting old IDs.

    A sub-unit's slides cover only part of the lecture (owner 2026-11-18: slides are
    made per sub-unit), so its sentence numbers differ from the lecture's; every case
    is bound to his words. With partial=True a case whose words are not in this part
    is not this part's case; an ambiguous quote is still an error."""
    by_id = {line['id']: line['text'] for line in (source_sentences or [])}
    resolved = []
    for case in cases:
        bound = {'source_text': 'at', 'from_text': 'from', 'to_text': 'to'}
        found = {}
        for field, key in bound.items():
            if not case.get(field):
                continue
            explicit_id = case.get(key) if case.get('owner') == 'argument' else None
            if explicit_id and by_id.get(explicit_id) == case[field]:
                found[key] = explicit_id
                continue
            matches = [line['id'] for line in (source_sentences or []) if line['text'] == case[field]]
            if len(matches) > 1 or (not matches and not partial):
                raise ValueError('Owner case source quote is missing or ambiguous')
            found[key] = matches[0] if matches else None
        if partial and (None in found.values() or (case['kind'] != 'no_title' and not found)):
            continue
        resolved.append({**case, **found})
    return resolved


def timing_corrections(slides, cases, source_sentences):
    """Only uniquely identified, text-bound owner timing prescriptions are executable."""
    corrections = []
    for case in resolve_cases(cases, source_sentences):
        if not case.get('source_text') or case['kind'] not in ('point', 'not_before'):
            continue
        if not check_cases(slides, [case], source_sentences):
            continue
        if case['kind'] == 'point':
            slide = _on_screen(slides, case['at'])
            candidates = [(slide, p) for p in (slide or {}).get('points', [])
                          if (p['text'] == case['point_text'] if case.get('point_text')
                              else re.search(case['pattern'], p['text']))]
        else:
            candidates = [(s, p) for s in slides for p in s['points']
                          if p['sentence'] < case['at'] and re.search(case['pattern'], p['text'])]
            if not candidates:
                continue
        if len(candidates) != 1:
            raise ValueError('Owner timing requirement has no unique existing point')
        slide, point = candidates[0]
        if point['sentence'] != case['at']:
            corrections.append({'slide': slide['first'], 'current_sentence': point['sentence'],
                                'proposed_sentence': case['at'], 'authority': 'owner_case',
                                'source_text': case['source_text'], 'requirement': case['why']})
    return corrections


def check_cases(slides: list[dict[str, Any]], cases: list[dict[str, Any]], source_sentences=None, *, partial=False,
                notes: list[str] | None = None) -> list[str]:
    try:
        cases = resolve_cases(cases, source_sentences, partial=partial)
    except ValueError as error:
        return [str(error)]
    problems = []
    timing = {line["id"]: line["start"] for line in source_sentences or [] if "start" in line}
    for case in cases:
        kind, why = case["kind"], case["why"]
        said = "論證層所列分項" if case.get("owner") == "argument" else "負責人指出過"
        if kind == "no_title":
            bad = [s["title"] for s in slides if re.search(case["pattern"], s["title"])]
            if bad:
                problems.append(f"{said}：{why}（現在有「{bad[0]}」）")
        elif kind == "one_slide":
            if _on_screen(slides, case["from"]) is not _on_screen(slides, case["to"]):
                problems.append(f"{said}：{why}（{case['from']} 與 {case['to']} 不在同一張）")
        elif kind == "branch_start":
            # The screen changes when he starts a branch: a new slide or a new point
            # within 15 seconds. The owner's U03 key reports the delay in seconds; it does
            # not reject the outline (owner 2026-12-01), so it goes to notes, never problems.
            if notes is None:
                continue
            begin = timing.get(case["at"])
            changes = [s["first"] for s in slides] + [p["sentence"] for s in slides for p in s.get("points", [])]
            if not any(sid == case["at"] or (begin is not None and sid in timing
                       and 0 <= timing[sid] - begin <= 15) for sid in changes):
                later = sorted(sid for sid in changes if sid > case["at"])
                gap = (f"，下一次變化在 {later[0]}" + (f"，晚 {timing[later[0]] - begin:.0f} 秒"
                       if begin is not None and later[0] in timing else "")) if later else ""
                notes.append(f"{said}：{why}（{case['at']} 畫面沒有變化{gap}）")
        elif kind == "point":
            slide = _on_screen(slides, case["at"])
            shown = [p for p in (slide or {}).get("points", []) if p["sentence"] <= case["at"]]
            if not shown or not re.search(case["pattern"], shown[-1]["text"]):
                current = shown[-1]["text"] if shown else "（沒有要點）"
                problems.append(f"{said}：{why}（{case['at']} 時畫面是「{current}」）")
        elif kind == "required_point":
            slide = _on_screen(slides, case["at"])
            points = (slide or {}).get("points", [])
            if not any(re.search(case["pattern"], point["text"]) for point in points):
                problems.append(f"承重論證缺漏（{case['at']}）：{why}")
        elif kind == "not_before":
            early = [(s["title"], p) for s in slides for p in s["points"]
                     if p["sentence"] < case["at"] and re.search(case["pattern"], p["text"])]
            if early:
                problems.append(f"{said}：{why}（「{early[0][1]['text']}」在 {early[0][1]['sentence']} 就出現）")
        elif kind == "note":
            slide = _on_screen(slides, case["at"]) or {}
            marked = {n.get("verse") for n in slide.get("inline_notes", [])
                      if n.get("span") == case["span"] and n["sentence"] <= case["at"]}
            missing = [v for v in case["verses"] if v not in marked]
            if missing:
                problems.append(f"{said}：{why}（第 {missing} 節沒有標出「{case['span']}」）")
        else:
            raise ValueError(f"unknown slide case kind: {kind}")
    return problems
