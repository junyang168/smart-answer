"""Find the Claims that span units of one series and link the unit Claims to them (#889).

Design: docs/wang-knowledge-platform/10-extraction/series_argument_design.md.
One GPT call reads every unit's Claims with the sentences they were made in; the
program checks every endpoint, sentence and support count before anything is saved.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline.claim_unit_argument import DIGRESSION_RULE, SPEAKER_RULE

VERSION = "series_argument_candidate_v1"
TEXT = {"type": "string"}
IDS = creation.array(TEXT)
RELATIONS = ["supports", "answers", "refutes", "qualifies"]
# Where each top-level unit Claim goes: up into the series, or it stays in its unit and why.
DISPOSITIONS = ["series", "reading_method", "application", "side_topic", "unit_only"]
GRAPH = creation.schema("series_argument", {
    "question": creation.object_schema({"existing_claim": TEXT, "statement": TEXT, "at": IDS}),
    "series_claims": creation.array(creation.object_schema({"id": TEXT, "existing_claim": TEXT, "statement": TEXT, "at": IDS})),
    "edges": creation.array(creation.object_schema({
        "from_id": TEXT, "to_id": TEXT, "relation": {"type": "string", "enum": RELATIONS},
        "reason": TEXT, "at": IDS, "attribution": {"type": "string", "enum": ["explicit", "editorial"]}})),
    "unit_claims": creation.array(creation.object_schema({
        "id": TEXT, "place": {"type": "string", "enum": DISPOSITIONS}, "note": TEXT})),
    "gaps": creation.array(creation.object_schema({"description": TEXT, "at": IDS})),
})
PROMPT = (
    "你是系列讲课的论证整理者。输入是同一系列各单元已经生成的Claim，每条带它在原文中作出的句子，"
    "句子编号形如U03#41；还有各单元仍未回答的问题。各单元内部的论证已经完整，不要重做。"
    "你的任务是找出跨单元的Claim：教授在某处作出的归结判断，要靠两个以上单元的Claim共同支持。"
    "先找整个系列在回答的问题。若某条单元Claim已写出这个问题，existing_claim填它的编号（如U02/C002），"
    "statement照抄它的陈述，at填它的句子；否则existing_claim留空，自己写陈述。"
    "series_claims每条编号S1、S2等，陈述照单元Claim的写法写成可核对的判断；at只能引用教授亲口作此归结的句子，"
    "且全部出自同一讲。找不到他的归结句，就不建这条跨单元Claim。"
    "若某条单元Claim本身就是他的归结句、又有其他单元的Claim支持它，就用它作跨单元Claim：existing_claim填它的编号，"
    "statement照抄，at填它的句子；不要因为它已在单元里，就把其他单元的Claim直接连到系列问题而略过这一层。"
    "系列问题若分几部分，每一部分的回答各是一条跨单元Claim，再用answers连到Q。"
    "edges把单元Claim（写作U05/C003）连到跨单元Claim或系列问题（写作Q），也可连跨单元Claim之间。"
    "每条跨单元Claim至少要有两个不同单元的Claim支持。reason说清这条单元Claim证明了跨单元Claim的哪一部分；"
    "at列能证实这条关系的句子。教授亲口把这一步连到总问题或归结判断上，标explicit；"
    "只是你读出的连接，标editorial。"
    "只因讲到同一节经文、用了同一个词或录音相邻，不得连边。"
    "读经方法、生活应用、旁支故事不连到系列问题下；它们留在各自的单元，不算遗漏。"
    "单元内已经支持某条Claim的下级Claim，不必再连上来，连它的上级即可。"
    "若几个单元在反驳同一个对方的看法，这个反驳本身也是一条跨单元Claim，各单元的反驳理由连到它；"
    "不要把反驳并进它所支持的正面结论，反驳单独一条，再用supports连到它支持的结论。"
    "单元Claim若直接回答系列问题的某一部分，即使带着劝勉语气，也算series，不算application。"
    "每个单元标了top的Claim（单元内没有再支持别的节点），unit_claims都要逐条给去向，一条不漏："
    "series表示它支持跨单元Claim或系列问题，必须有从它出发的边；reading_method、application、side_topic"
    "分别是读经方法、生活应用、旁支；unit_only是本单元自己的判断，与系列的问题无关。note写一句理由。"
    "gaps只列读完后仍无法落实的必要连接。不用任何外部资料。"
) + SPEAKER_RULE + DIGRESSION_RULE


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_series(series_dir: Path):
    """Every unit's Claims and the sentences they were made in, keyed U03#41."""
    seg = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))
    units, sentences, claims, shas = [], {}, {}, {}
    for row in seg["units"]:
        uid = row["unit_id"]
        path = series_dir / "units" / uid / "unit-argument.json"
        if not path.exists():
            raise ValueError(f"unit {uid} has no unit-argument.json; finish every unit first")
        shas[uid] = _sha(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data["sentences"]
        unit_claims, opened = [], []
        for nid, node in data["nodes"].items():
            if node["kind"] == "claim":
                ref = f"{uid}/{nid}"
                ids = [f"{uid}#{i}" for i in node["at"]]
                for i, sid in zip(node["at"], ids):
                    r = rows[i - 1]
                    sentences[sid] = dict(unit=uid, source_id=r["source_id"], paragraph=r["paragraph"],
                                          paragraph_id=r.get("paragraph_id"), start_ms=r.get("start_ms"),
                                          text=r["text"])
                claims[ref] = dict(unit=uid, statement=node["statement"], at=ids)
                unit_claims.append({"id": ref, "statement": node["statement"],
                                    "sentences": [[sid, sentences[sid]["text"]] for sid in ids]})
        has_out = {e["from_id"] for e in data["edges"]
                   if e["relation"] in ("supports", "answers", "refutes", "qualifies", "illustrates")}
        for item in unit_claims:
            item["top"] = item["id"].split("/", 1)[1] not in has_out
            claims[item["id"]]["top"] = item["top"]
        inner = [[f"{uid}/{e['from_id']}", e["relation"], f"{uid}/{e['to_id']}"] for e in data["edges"]
                 if f"{uid}/{e['from_id']}" in claims and f"{uid}/{e['to_id']}" in claims]
        for q in data.get("question_states", []):
            if q["state"] != "answered" and q["question_id"] in data["nodes"]:
                opened.append({"statement": data["nodes"][q["question_id"]]["statement"], "remaining": q["remaining"]})
        lectures = sorted({r["source_id"] for r in rows})
        units.append({"unit": uid, "title": row.get("title", uid), "lectures": lectures,
                      "claims": unit_claims, "claim_edges": inner, "open_questions": opened})
    return seg, units, sentences, claims, shas


def normalize(answer):
    """A reused unit Claim is the series Claim: rename edges that still use its unit id,
    drop the self-loop that renaming creates, and place it in the series. Reader-visible
    statements are untouched; every change is returned for the record."""
    reused = {c["existing_claim"]: c["id"] for c in answer["series_claims"] if c["existing_claim"]}
    if answer["question"]["existing_claim"]:
        reused[answer["question"]["existing_claim"]] = "Q"
    changes, edges = [], []
    for e in answer["edges"]:
        a, b = reused.get(e["from_id"], e["from_id"]), reused.get(e["to_id"], e["to_id"])
        if (a, b) != (e["from_id"], e["to_id"]):
            changes.append({"edge": [e["from_id"], e["relation"], e["to_id"]], "renamed": [a, b], "dropped": a == b})
        if a != b:
            edges.append({**e, "from_id": a, "to_id": b})
    places = []
    for u in answer["unit_claims"]:
        if u["id"] in reused and u["place"] != "series":
            changes.append({"place": u["id"], "before": u["place"], "after": "series"})
            u = {**u, "place": "series"}
        places.append(u)
    return {**answer, "edges": edges, "unit_claims": places}, changes


def check(answer, sentences, claims):
    def ids_ok(values, what):
        if not values or len(set(values)) != len(values) or any(v not in sentences for v in values):
            raise ValueError(f"{what} cites sentences outside the input: {values}")

    q = answer["question"]
    ids_ok(q["at"], "series question")
    if q["existing_claim"] and q["existing_claim"] not in claims:
        raise ValueError(f"series question cites unknown Claim {q['existing_claim']}")
    if not q["statement"].strip():
        raise ValueError("series question needs a statement")
    series = {}
    for c in answer["series_claims"]:
        key = c["id"]
        if not key.strip() or key in series or key in claims or key == "Q" or not c["statement"].strip():
            raise ValueError(f"invalid or duplicate series Claim {key}")
        if c["existing_claim"] and c["existing_claim"] not in claims:
            raise ValueError(f"series Claim {key} reuses unknown Claim {c['existing_claim']}")
        ids_ok(c["at"], f"series Claim {key}")
        if len({sentences[s]["source_id"] for s in c["at"]}) != 1:
            raise ValueError(f"series Claim {key} cites more than one lecture")
        series[key] = c
    nodes = set(series) | set(claims) | {"Q"}
    seen = set()
    units_for = {k: {claims[c["existing_claim"]]["unit"]} if c["existing_claim"] else set() for k, c in series.items()}
    reused = {c["existing_claim"]: k for k, c in series.items() if c["existing_claim"]}
    if q["existing_claim"]:
        reused[q["existing_claim"]] = "Q"
    for e in answer["edges"]:
        a, b = e["from_id"], e["to_id"]
        sig = (a, b, e["relation"])
        if a not in nodes or b not in nodes or a == b or sig in seen or not e["reason"].strip():
            raise ValueError(f"invalid series edge {a} {e['relation']} {b}")
        if a in reused or b in reused:
            raise ValueError(f"series edge {a} -> {b} uses {a if a in reused else b}; refer to it by its series id {reused.get(a) or reused.get(b)}")
        if b in claims:
            raise ValueError(f"series edge {a} -> {b} points into a unit; unit edges belong to the unit")
        ids_ok(e["at"], f"edge {a}->{b}")
        seen.add(sig)
        if b in series and a in claims:
            units_for[b].add(claims[a]["unit"])
    for key, units in units_for.items():
        if len(units) < 2:
            raise ValueError(f"series Claim {key} is supported by {len(units)} unit(s); a cross-unit Claim needs two")
    tops = {k for k, c in claims.items() if c.get("top")}
    placed = [u["id"] for u in answer["unit_claims"]]
    if len(placed) != len(set(placed)) or set(placed) != tops:
        missing, extra = sorted(tops - set(placed)), sorted(set(placed) - tops)
        raise ValueError(f"every top-level unit Claim needs one place; missing {missing[:8]}, not top-level {extra[:8]}")
    sources = {e["from_id"] for e in answer["edges"]} | set(reused) | {q["existing_claim"]}
    for u in answer["unit_claims"]:
        if (u["place"] == "series") != (u["id"] in sources):
            raise ValueError(f"{u['id']} place {u['place']} disagrees with its series edges")
    for g in answer["gaps"]:
        ids_ok(g["at"], "gap")
    return series


def run(series_dir, root, ports):
    series_dir, root = Path(series_dir), Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "series-argument.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seg, units, sentences, claims, shas = load_series(series_dir)

        def unchanged():
            for uid, sha in shas.items():
                if _sha(series_dir / "units" / uid / "unit-argument.json") != sha:
                    raise ValueError(f"unit {uid} changed during the series argument run")

        content = {"series": seg.get("series", series_dir.name), "units": units}
        answer = None
        for attempt in (1, 2):
            reply = creation.call(root / f"attempt-{attempt}", ports, "creation_series_argument",
                                  content if attempt == 1 else {**content, "previous_error": error},
                                  GRAPH, PROMPT, unchanged)
            try:
                fixed, changes = normalize(reply)
                check(fixed, sentences, claims)
                answer = fixed
                if changes:
                    artifacts.save(root / f"attempt-{attempt}" / "normalized.json", changes)
                break
            except ValueError as exc:
                error = str(exc)
                artifacts.save(root / f"attempt-{attempt}" / "rejected.json", {"error": error})
        if answer is None:
            raise ValueError(f"series argument rejected twice: {error}")
        cited = sorted({s for part in [answer["question"]["at"]]
                        + [c["at"] for c in answer["series_claims"]]
                        + [e["at"] for e in answer["edges"]] for s in part})
        result = dict(version=VERSION, status="candidate", series=series_dir.name, unit_sha256=shas,
                      model=ports.identity["gpt"], question=answer["question"],
                      series_claims=answer["series_claims"], edges=answer["edges"], gaps=answer["gaps"],
                      unit_claim_places=answer["unit_claims"],
                      unit_claims={k: {"statement": claims[k]["statement"], "unit": claims[k]["unit"]}
                                   for k in sorted({e["from_id"] for e in answer["edges"]} & set(claims))},
                      sentences={s: sentences[s] for s in cited}, production_writes=0)
        artifacts.save(root / "series-argument.json", result)
        return dict(status="candidate", path=str(root / "series-argument.json"),
                    series_claims=len(answer["series_claims"]), edges=len(answer["edges"]))
