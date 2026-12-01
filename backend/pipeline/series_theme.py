"""Find the themes of one series: questions that several units each answer a part of (#913).

Design: docs/wang-knowledge-platform/10-extraction/series_theme_design.md.
Narrow steps, each saved before the next reads it, in the order a person works:
1. program: one card per unit (passage, the questions he asked in it, its top-level conclusions);
2. GPT: which questions two or more units answer parts of, and what part each unit answers;
2b. GPT: are some of those questions parts of one larger question; if so they become one theme with parts;
2c. GPT: for a theme whose members are consecutive units, is it a shared question or one story the unit cut split;
3a. Jev: ranks each remaining unit's conclusions against each theme question (decides nothing);
3b. GPT: for the units not yet members, is any conclusion answering a theme's question;
4. GPT: does each member's evidence really answer the question, or only share a word or a verse.
The program checks every unit, Claim and sentence before anything is saved.
"""

from __future__ import annotations

import fcntl
import json
from pathlib import Path

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline.claim_unit_argument import SPEAKER_RULE
from backend.pipeline.series_argument import TOP, _ids_ok, _sha, _step, rank

VERSION = "series_themes_candidate_v1"
TEXT = {"type": "string"}
IDS = creation.array(TEXT)
SOURCES = ["unit_question", "his_words", "editorial"]
VERDICTS = ["holds", "weak", "wrong"]

COMMON = (
    "输入是一个系列各单元已经生成的结果：经文范围、他在单元里提出的问题（带状态与原句）、单元的顶层结论。"
    "结论编号形如U07/C019，句子编号形如U07#78，问题编号形如U07/N1。各单元内部的论证已经完整，不要重做，不用任何外部资料。"
) + SPEAKER_RULE

THEMES = creation.schema("series_themes", {
    "themes": creation.array(creation.object_schema({
        "id": TEXT,
        "question": creation.object_schema({
            "statement": TEXT, "source": {"type": "string", "enum": SOURCES}, "ref": TEXT}),
        "members": creation.array(creation.object_schema({
            "unit": TEXT, "part": TEXT, "claims": IDS}))})),
    "none_reason": TEXT})
THEMES_PROMPT = (
    "你是系列讲课的论证整理者。这一步只回答：这个系列里，有哪些问题是两个以上单元各回答了一部分。"
    "每个主题给：id（T1、T2……）；question：statement是这个问题，source说明它从哪来——unit_question是某个单元里他提出的问题，"
    "ref填那个问题的编号（形如U07/N1）；his_words是他明说「要弄清楚才能了解……」「以后再讲」之类的话，ref填记下这句话的结论或问题的编号；"
    "editorial是都不是、你归纳出来的，ref留空。优先用他提出的问题，不要把话题改写成问题。ref所在的单元必须是这个主题的成员。"
    "members每个单元一条：unit；part说明它回答了这个问题的哪一部分；claims列它那一部分的结论编号，只能是那个单元自己的。"
    "规则：1. 主题是一个问题，不是一个话题或一个词。2. 至少两个单元；只有一个单元回答的是那个单元自己的问题，不是主题。"
    "3. 相邻单元只因为讲同一段经文的前半与后半、没有共同的问题，不是主题。"
    "4. 读经方法与背景（例：历史背景能化解表面矛盾、原文要学对）不是主题，因为它们不回答某个问题。"
    "5. 一个单元可以属于几个主题，也可以不属于任何主题。6. 前一个单元留待的问题，后面单元作了答，要连起来看。"
    "7. 只因为讲到同一节经文或用了同一个词，不算回答同一个问题。"
    "8. 没有主题时themes留空，none_reason说明为什么，不要凑。"
) + COMMON

MEMBERS = creation.schema("series_theme_members", {
    "decisions": creation.array(creation.object_schema({
        "unit": TEXT, "theme": TEXT, "member": {"type": "boolean"},
        "part": TEXT, "claims": IDS, "reason": TEXT}))})
MEMBERS_PROMPT = (
    "你是系列讲课的论证整理者。主题和它们的问题已经定好，见themes。每个单元带它最可能回答某个主题的两条结论，见candidates。"
    "这一步只回答：这个单元有没有结论在回答这个主题的问题。decisions对每个（unit，theme）候选恰好一条：member为真时，"
    "part说明它回答了这个问题的哪一部分，claims列该单元回答的结论编号（只能是该单元自己的）；"
    "为假时part、claims可空，reason说明它为什么不是。只因为讲到同一节经文、用了同一个词、经文相邻，不算回答同一个问题。"
    "读经方法、生活应用、旁支不算。"
) + COMMON

MERGE = creation.schema("series_theme_merge", {
    "groups": creation.array(creation.object_schema({
        "question": creation.object_schema({
            "statement": TEXT, "source": {"type": "string", "enum": SOURCES}, "ref": TEXT}),
        "themes": IDS, "reason": TEXT}))})
MERGE_PROMPT = (
    "你是系列讲课的论证整理者。上一步已经找出几个主题（themes），每个是几个单元共同回答的一个问题。"
    "这一步只回答：其中有没有几个主题，其实是同一个更大问题的几个部分。groups每组一条：themes列这几个主题的id（至少两个）；"
    "question是那个更大的问题，source与ref的规则同上一步：unit_question填他在某单元提出的问题编号，his_words填记下他明说这个问题的结论或问题编号，"
    "都找不到才用editorial、ref留空；ref所在的单元必须是这一组某个主题的成员。reason说明这几个子问题怎样合起来回答那个大问题。"
    "规则：1. 先看各单元里他提出的问题与结论，他的总问题往往在那里（例：先问一个总问题，再逐一回答其中的几点）。"
    "2. 只因为讲到同一段经文、同一个人物或同一个话题，不合并；子问题的答案要合起来才回答大问题。"
    "3. 一个主题最多进一组。4. 没有可合并的，groups留空，不要凑。"
) + COMMON

SPLIT = creation.schema("series_theme_split", {
    "items": creation.array(creation.object_schema({
        "theme": TEXT, "verdict": {"type": "string", "enum": ["question", "one_story"]}, "detail": TEXT}))})
SPLIT_PROMPT = (
    "你是系列讲课的论证整理者。下面每个主题的成员都是前后相连的单元，每个成员带它的经文范围、它回答的那一部分和结论原句。"
    "单元是按讲课顺序切的，一段经文或一个故事有时被切在两个单元里。这一步只回答：每个主题是这几个单元在回答他的同一个问题，"
    "还是同一段经文、同一个故事讲到一半被单元分界切开。question=几个单元各回答这个问题的一部分；"
    "one_story=后一个单元只是把前一个单元的故事或经文讲完，没有一个两边都在回答的问题。items对每个主题恰好一条，detail说明依据。"
) + COMMON

CHECK = creation.schema("series_theme_check", {
    "items": creation.array(creation.object_schema({
        "theme": TEXT, "unit": TEXT, "verdict": {"type": "string", "enum": VERDICTS}, "detail": TEXT}))})
CHECK_PROMPT = (
    "你是系列讲课的论证整理者。每个主题有一个问题和若干成员单元，每个成员带它回答的那一部分和它的结论原句。"
    "这一步只回答：每个成员的依据是否真的回答了这个问题。holds=是它的一部分答案；weak=只是相关、没有直接回答；"
    "wrong=只是讲到同一节经文、同一个词或话题相近，并不回答这个问题。items对每个（theme，unit）恰好一条，detail说明依据。"
) + COMMON

# Jev ranks; it decides nothing (owner 2026-11-17).
THEME_NOUL = {
    "instructions": "`claim` 是教授在一個單元裡的判斷，`his_words` 是他作出這個判斷的原話；`target` 是整個系列的一個主題問題。"
                    "一步步讀：claim 回答了 target 這個問題的一部分嗎？只因講到同一節經文、用了同一個詞，不算。",
    "criteria": {"true": "claim 是 target 這個問題的一部分答案或理由",
                 "false": "claim 與這個問題無關，或只是話題相近、同一段經文，或是讀經方法、生活應用、旁支"}}


def load_cards(series_dir: Path):
    """One card per unit, plus the sentences, top-level conclusions and file shas the later steps check against."""
    seg = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))
    cards, sentences, claims, shas, questions = [], {}, {}, {}, {}
    for row in seg["units"]:
        uid = row["unit_id"]
        path = series_dir / "units" / uid / "unit-argument.json"
        if not path.exists():
            raise ValueError(f"unit {uid} has no unit-argument.json; finish every unit first")
        shas[uid] = _sha(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        rows, nodes = data["sentences"], data["nodes"]

        def ids(at, uid=uid, rows=rows):
            out = []
            for i in at:
                r = rows[i - 1]
                sid = f"{uid}#{i}"
                sentences[sid] = dict(unit=uid, source_id=r["source_id"], paragraph=r["paragraph"],
                                      paragraph_id=r.get("paragraph_id"), start_ms=r.get("start_ms"), text=r["text"])
                out.append(sid)
            return out

        states = {q["question_id"]: q for q in data.get("question_states", [])}
        claim_ids = {k for k, n in nodes.items() if n["kind"] == "claim"}
        below = {e["from_id"] for e in data["edges"] if e["to_id"] in claim_ids
                 and e["relation"] in ("supports", "qualifies", "illustrates")}
        asked, concluded = [], []
        for k, n in nodes.items():
            if n["kind"] == "question":
                state = states.get(k, {})
                at = ids(n["at"])
                questions[f"{uid}/{k}"] = {"unit": uid, "at": at}
                asked.append({"id": f"{uid}/{k}", "statement": n["statement"], "state": state.get("state", "open"),
                              "remaining": state.get("remaining", ""), "sentences": [[s, sentences[s]["text"]] for s in at]})
            elif k in claim_ids and k not in below:
                ref = f"{uid}/{k}"
                claims[ref] = dict(unit=uid, statement=n["statement"], at=ids(n["at"]))
                concluded.append({"id": ref, "statement": n["statement"]})
        cards.append({"unit": uid, "title": row.get("title", uid), "passage": row.get("passage", ""),
                      "questions": asked, "conclusions": concluded})
    return seg, cards, sentences, claims, shas, questions


def _unit_ids(values, unit, sentences, what):
    _ids_ok(values, sentences, what)
    if any(sentences[v]["unit"] != unit for v in values):
        raise ValueError(f"{what} cites a sentence from another unit")


def check_themes(r, cards, sentences, claims, questions):
    units = {c["unit"] for c in cards}
    ids = [t["id"] for t in r["themes"]]
    if len(set(ids)) != len(ids) or any(not i.strip() for i in ids):
        raise ValueError("theme ids must be distinct")
    if not r["themes"] and not r["none_reason"].strip():
        raise ValueError("no theme needs a reason")
    for t in r["themes"]:
        members = [m["unit"] for m in t["members"]]
        if len(set(members)) != len(members) or len(members) < 2 or any(u not in units for u in members):
            raise ValueError(f"{t['id']} needs two or more distinct units of this series, one entry each")
        _check_question(t["question"], members, claims, questions, t["id"])
        for m in t["members"]:
            if not m["part"].strip() or not m["claims"]:
                raise ValueError(f"{t['id']}/{m['unit']} needs the part it answers and its conclusions")
            if any(claims.get(c, {}).get("unit") != m["unit"] for c in m["claims"]):
                raise ValueError(f"{t['id']}/{m['unit']} cites a conclusion that is not that unit's")


def _check_question(q, members, claims, questions, what):
    if not q["statement"].strip():
        raise ValueError(f"{what} needs a question")
    ref = q["ref"]
    if q["source"] == "unit_question" and questions.get(ref, {}).get("unit") not in members:
        raise ValueError(f"{what} cites {ref!r}, which is not a question of one of its member units")
    if q["source"] == "his_words":
        holder = questions.get(ref, {}).get("unit") or claims.get(ref, {}).get("unit")
        if holder not in members:
            raise ValueError(f"{what} cites {ref!r} for his words, which is not in one of its member units")


def check_merge(r, themes, claims, questions):
    seen = set()
    for i, g in enumerate(r["groups"], 1):
        ids = g["themes"]
        if len(set(ids)) != len(ids) or len(ids) < 2 or any(t not in themes for t in ids):
            raise ValueError(f"group {i} needs two or more distinct themes from the input")
        if seen & set(ids):
            raise ValueError(f"group {i} reuses a theme already in another group")
        seen |= set(ids)
        if not g["reason"].strip():
            raise ValueError(f"group {i} needs its reason")
        members = {m["unit"] for t in ids for m in themes[t]["members"]}
        _check_question(g["question"], members, claims, questions, f"group {i}")


def merge(themes, groups, ground):
    """Each group becomes one theme: its question is the larger one, its parts are the sub-themes, a unit in several
    parts is one member carrying all its conclusions. Themes in no group stay as they are."""
    out, taken = {}, set()
    for g in groups:
        first = g["themes"][0]
        members = {}
        for tid in g["themes"]:
            for m in themes[tid]["members"]:
                x = members.setdefault(m["unit"], dict(unit=m["unit"], part="", claims=[], at=[], how=m["how"]))
                x["part"] = "；".join(p for p in (x["part"], m["part"]) if p)
                x["claims"] += [c for c in m["claims"] if c not in x["claims"]]
                x["at"] = sorted(set(x["at"]) | set(m["at"]))
        out[first] = {"id": first, "question": ground(g["question"]), "merge_reason": g["reason"],
                      "parts": [{"id": t, "question": themes[t]["question"],
                                 "units": [m["unit"] for m in themes[t]["members"]]} for t in g["themes"]],
                      "members": list(members.values())}
        taken |= set(g["themes"])
    for tid, t in themes.items():
        if tid not in taken:
            out[tid] = t
    return dict(sorted(out.items(), key=lambda kv: int(kv[0][1:]) if kv[0][1:].isdigit() else 0))


def consecutive(units, order):
    pos = sorted(order.index(u) for u in units)
    return pos == list(range(pos[0], pos[0] + len(pos)))


def check_verdicts_by_theme(r, asked):
    got = [x["theme"] for x in r["items"]]
    if len(got) != len(set(got)) or set(got) != set(asked):
        raise ValueError(f"need exactly one verdict per theme; missing {sorted(set(asked) - set(got))}")
    if any(not x["detail"].strip() for x in r["items"]):
        raise ValueError("every verdict needs its detail")


def check_members(r, asked, claims):
    got = [(x["unit"], x["theme"]) for x in r["decisions"]]
    if len(got) != len(set(got)) or set(got) != set(asked):
        raise ValueError(f"need exactly one decision per candidate; missing {sorted(set(asked) - set(got))}, "
                         f"not asked {sorted(set(got) - set(asked))}")
    for x in r["decisions"]:
        if not x["reason"].strip() and not x["member"]:
            raise ValueError(f"{x['unit']}/{x['theme']} needs a reason")
        if x["member"]:
            if not x["part"].strip() or not x["claims"] \
                    or any(claims.get(c, {}).get("unit") != x["unit"] for c in x["claims"]):
                raise ValueError(f"{x['unit']}/{x['theme']} is a member: needs its part and that unit's conclusions")


def check_verdicts(r, asked):
    got = [(x["theme"], x["unit"]) for x in r["items"]]
    if len(got) != len(set(got)) or set(got) != set(asked):
        raise ValueError(f"need exactly one verdict per member; missing {sorted(set(asked) - set(got))}")
    if any(not x["detail"].strip() for x in r["items"]):
        raise ValueError("every verdict needs its detail")


def _evidence(claim_ids, claims, sentences):
    return [{"id": c, "statement": claims[c]["statement"],
             "sentences": [[s, sentences[s]["text"]] for s in claims[c]["at"]]} for c in claim_ids]


def run(series_dir, root, ports):
    series_dir, root = Path(series_dir), Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "series-themes.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seg, cards, sentences, claims, shas, questions = load_cards(series_dir)

        def unchanged():
            for uid, sha in shas.items():
                if _sha(series_dir / "units" / uid / "unit-argument.json") != sha:
                    raise ValueError(f"unit {uid} changed during the theme run")

        series = seg.get("series", series_dir.name)
        found = _step(root, "themes", ports, {"series": series, "units": cards}, THEMES, THEMES_PROMPT,
                      lambda r: check_themes(r, cards, sentences, claims, questions), unchanged)
        def at_of(claim_ids):
            return sorted({x for c in claim_ids for x in claims[c]["at"]})

        def ground(q):
            """The sentences of the Question or conclusion the theme question is taken from; the program writes them."""
            holder = questions.get(q["ref"]) or claims.get(q["ref"]) or {}
            return {**q, "at": list(holder.get("at", []))}

        themes = {t["id"]: {**t, "question": ground(t["question"]),
                            "members": [dict(m, at=at_of(m["claims"]), how="found") for m in t["members"]]}
                  for t in found["themes"]}
        merged = {"groups": []}
        if len(themes) > 1:
            content = {"series": series, "units": cards, "themes": [
                {"id": tid, "question": t["question"]["statement"], "members": [
                    {"unit": m["unit"], "part": m["part"], "claims": m["claims"]} for m in t["members"]]}
                for tid, t in themes.items()]}
            merged = _step(root, "merge", ports, content, MERGE, MERGE_PROMPT,
                           lambda r: check_merge(r, themes, claims, questions), unchanged)
            themes = merge(themes, merged["groups"], ground)
        # Step 2c: a theme whose members are consecutive units may be one story cut by the unit boundary.
        order = [c["unit"] for c in cards]
        passage = {c["unit"]: c["passage"] for c in cards}
        adjacent = [tid for tid, t in themes.items() if consecutive([m["unit"] for m in t["members"]], order)]
        split = {"items": []}
        if adjacent:
            content = {"themes": [{"id": tid, "question": themes[tid]["question"]["statement"], "members": [
                {"unit": m["unit"], "passage": passage[m["unit"]], "part": m["part"],
                 "claims": _evidence(m["claims"], claims, sentences)} for m in themes[tid]["members"]]}
                for tid in adjacent]}
            split = _step(root, "split", ports, content, SPLIT, SPLIT_PROMPT,
                          lambda r: check_verdicts_by_theme(r, adjacent), unchanged)
        dropped = {x["theme"]: x["detail"] for x in split["items"] if x["verdict"] == "one_story"}
        one_story = [{"id": tid, "question": themes[tid]["question"]["statement"],
                      "units": [m["unit"] for m in themes[tid]["members"]], "detail": dropped[tid]} for tid in dropped]
        themes = {tid: t for tid, t in themes.items() if tid not in dropped}
        scores = {}
        if themes:
            # Step 3: units that are not yet members of a theme, each with its two best (conclusion, theme) pairs.
            nodes = {tid: {"statement": t["question"]["statement"]} for tid, t in themes.items()}
            member_of = {tid: {m["unit"] for m in t["members"]} for tid, t in themes.items()}
            wanted = sorted(c for c, v in claims.items() if any(v["unit"] not in member_of[t] for t in themes))
            scores = rank(root, ports, wanted, claims, sentences, nodes, noul=THEME_NOUL)
            artifacts.save(root / "rank" / "scores.json", scores)
            asked, content_units = [], []
            for card in cards:
                u = card["unit"]
                pairs = sorted(((s, c, t) for c in wanted if claims[c]["unit"] == u
                                for t, s in scores[c].items() if u not in member_of[t]), reverse=True)[:TOP]
                if not pairs:
                    continue
                asked += [(u, t) for t in sorted({t for _, _, t in pairs})]
                content_units.append({"unit": u, "title": card["title"], "candidates": [
                    {"theme": t, "claim": c, "statement": claims[c]["statement"],
                     "sentences": [[x, sentences[x]["text"]] for x in claims[c]["at"]]} for _, c, t in pairs]})
            if asked:
                content = {"themes": [{"id": t, "question": themes[t]["question"]["statement"]} for t in themes],
                           "units": content_units}
                reply = _step(root, "members", ports, content, MEMBERS, MEMBERS_PROMPT,
                              lambda r: check_members(r, asked, claims), unchanged)
                for x in reply["decisions"]:
                    if x["member"]:
                        themes[x["theme"]]["members"].append(
                            dict(unit=x["unit"], part=x["part"], claims=x["claims"], at=at_of(x["claims"]), how="added"))
            # Step 4: does each member's evidence answer the question?
            pairs = [(tid, m["unit"]) for tid, t in themes.items() for m in t["members"]]
            content = {"themes": [{"id": tid, "question": t["question"]["statement"], "members": [
                {"unit": m["unit"], "part": m["part"], "claims": _evidence(m["claims"], claims, sentences)}
                for m in t["members"]]} for tid, t in themes.items()]}
            verdicts = _step(root, "check", ports, content, CHECK, CHECK_PROMPT,
                             lambda r: check_verdicts(r, pairs), unchanged)
            by = {(x["theme"], x["unit"]): x for x in verdicts["items"]}
            for tid, t in list(themes.items()):
                for m in t["members"]:
                    m["verdict"], m["detail"] = by[(tid, m["unit"])]["verdict"], by[(tid, m["unit"])]["detail"]
                t["members"] = [m for m in t["members"] if m["verdict"] != "wrong"]
                if len(t["members"]) < 2:
                    del themes[tid]
        in_theme = {m["unit"] for t in themes.values() for m in t["members"]}
        cited = sorted({x for t in themes.values() for x in t["question"]["at"]}
                       | {x for t in themes.values() for m in t["members"] for x in m["at"]})
        result = dict(version=VERSION, status="candidate", series=series_dir.name, unit_sha256=shas,
                      model=ports.identity, themes=list(themes.values()), none_reason=found["none_reason"],
                      dropped_one_story=one_story, units_without_theme=[c["unit"] for c in cards if c["unit"] not in in_theme],
                      jev_scores=scores, sentences={x: sentences[x] for x in cited}, production_writes=0)
        artifacts.save(root / "themes.json", result)
        return dict(status="candidate", path=str(root / "themes.json"),
                    themes=[{"id": t["id"], "question": t["question"]["statement"],
                             "units": [m["unit"] for m in t["members"]]} for t in themes.values()],
                    units_without_theme=result["units_without_theme"])
