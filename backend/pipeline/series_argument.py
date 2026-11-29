"""Find the Claims that span units of one series and link the unit Claims to them (#889).

Design: docs/wang-knowledge-platform/10-extraction/series_argument_design.md.
Three narrow GPT calls, each saved before the next reads it, in the order a person works:
1. the question the series answers, and its parts;
2. for each part, the Claim where he states the answer, and the views he refutes;
3. for each top-level unit Claim, which of those it supports, or that it stays in its unit.
The program checks every endpoint and sentence before anything is saved.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline.claim_unit_argument import DIGRESSION_RULE, SPEAKER_RULE

VERSION = "series_argument_candidate_v2"
TEXT = {"type": "string"}
IDS = creation.array(TEXT)
ATTRIBUTION = {"type": "string", "enum": ["explicit", "editorial"]}
# Where a top-level unit Claim goes when it does not support the series.
STAYS = ["reading_method", "application", "side_topic", "unit_only"]

COMMON = (
    "输入是同一系列各单元已经生成的Claim，编号形如U03/C001，每条带它在原文中作出的句子，句子编号形如U03#41；"
    "还有各单元仍未回答的问题。各单元内部的论证已经完整，不要重做，不用任何外部资料。"
) + SPEAKER_RULE + DIGRESSION_RULE

QUESTION = creation.schema("series_question", {
    "existing_claim": TEXT, "statement": TEXT, "at": IDS,
    "parts": creation.array(creation.object_schema({"id": TEXT, "statement": TEXT}))})
QUESTION_PROMPT = (
    "你是系列讲课的论证整理者。这一步只回答一件事：整个系列在回答什么问题。"
    "units只列各单元Claim的陈述。opening是第一讲开头按录音顺序的原文。先在这里找教授自己交代这几讲要讲什么、为什么要讲的话，"
    "再看他接着讲的是什么；他若说要处理某个流行的看法对不对，问题就是这个看法对不对。"
    "分清他要回答的问题和他用来回答的方法（例如先分清经文里的提问）；方法不是总问题。"
    "若某条Claim已写出这个问题，existing_claim填它的编号，statement照抄它的陈述；否则existing_claim留空，"
    "照他的话写。at列他交代问题的句子，可用opening里的句子编号。"
    "问题若由几部分组成（例如他说有两个问题），parts逐一列出，编号P1、P2；只有一部分就列一条。"
    "不要回答问题，不要列答案。"
) + COMMON

ANSWERS = creation.schema("series_answers", {
    "answers": creation.array(creation.object_schema({
        "part": TEXT, "existing_claim": TEXT, "statement": TEXT, "at": IDS})),
    "refutations": creation.array(creation.object_schema({
        "id": TEXT, "existing_claim": TEXT, "statement": TEXT, "at": IDS,
        "supports": TEXT, "reason": TEXT, "attribution": ATTRIBUTION})),
    "gaps": creation.array(creation.object_schema({"description": TEXT, "at": IDS}))})
ANSWERS_PROMPT = (
    "你是系列讲课的论证整理者。系列问题及其各部分已经定好，见question。这一步只回答："
    "每一部分，教授在哪里亲口归结了答案；以及他反驳了哪些对方的看法。"
    "answers每部分恰好一条：找他归结这一部分答案的Claim，existing_claim填编号、statement照抄、at填它的句子；"
    "若他的归结句不在任何一条Claim里，existing_claim留空，照他的归结句写陈述，at填那几句，全部出自同一讲。"
    "选他最完整的那一次归结，不要把同一个答案的几个方面拆成几条。找不到他的归结，就在gaps说明，不要编。"
    "refutations列他在几个单元里反复反驳的对方看法，每条编号R1、R2，陈述写成他的否定（「某说法错了」），"
    "at填他说出这个否定的句子；supports填它所支持的那一部分的编号（P1等），reason说明反驳怎样支持那个答案。"
    "教授亲口把反驳连到答案上标explicit，你读出的标editorial。不要列各部分的支持理由，那是下一步。"
) + COMMON

PLACES = creation.schema("series_places", {
    "places": creation.array(creation.object_schema({
        "id": TEXT, "to": TEXT, "stays": {"type": "string", "enum": ["", *STAYS]},
        "reason": TEXT, "at": IDS, "attribution": ATTRIBUTION}))})
PLACES_PROMPT = (
    "你是系列讲课的论证整理者。系列问题、各部分的答案和反驳已经定好，见series。"
    "这一步只回答：每一条标了top的单元Claim，支持哪一个答案或反驳，还是留在单元里。逐条回答，一条不漏。"
    "to填它最直接支持的那一个编号（A1、A2、R1等）；不支持任何一个，to留空，stays填它为什么留在单元："
    "reading_method读经方法，application生活应用，side_topic旁支，unit_only本单元自己的判断。"
    "直接回答问题某一部分的Claim，即使带着劝勉语气，也算支持那个答案。"
    "只因讲到同一节经文、用了同一个词或录音相邻，不算支持。"
    "reason说清它证明了那个答案或反驳的哪一部分；at列能证实这一点的句子。"
    "教授亲口把这一步连到问题或答案上标explicit，你读出的标editorial。留在单元的，reason写一句理由，at填它自己的句子。"
) + COMMON

def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


OPENING_BYTES = 60000


def opening(series_dir: Path, seg, budget=OPENING_BYTES):
    """The first lecture in recording order, as the units hold it, up to a byte budget."""
    first = seg["sources"][0]["source_id"]
    rows, sentences, used = [], {}, 0
    for row in seg["units"]:
        uid = row["unit_id"]
        data = json.loads((series_dir / "units" / uid / "unit-argument.json").read_text(encoding="utf-8"))
        for i, r in enumerate(data["sentences"], 1):
            if r["source_id"] != first or r.get("modality") == "visual":
                continue
            sid = f"{uid}#{i}"
            used += len(r["text"].encode())
            if used > budget:
                return rows, sentences
            sentences[sid] = dict(unit=uid, source_id=r["source_id"], paragraph=r["paragraph"],
                                  paragraph_id=r.get("paragraph_id"), start_ms=r.get("start_ms"), text=r["text"])
            rows.append([sid, r["text"]])
    return rows, sentences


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
        # A Claim is subordinate only when it supports another Claim; answering its unit's
        # question or refuting a view is what a unit conclusion does (#889 round 5 missed five).
        claim_ids = {k for k, n in data["nodes"].items() if n["kind"] == "claim"}
        has_out = {e["from_id"] for e in data["edges"] if e["to_id"] in claim_ids
                   and e["relation"] in ("supports", "qualifies", "illustrates")}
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


def _ids_ok(values, sentences, what):
    if not values or len(set(values)) != len(values) or any(v not in sentences for v in values):
        raise ValueError(f"{what} cites sentences outside the input: {values}")


def _one_lecture(values, sentences, what):
    if len({sentences[v]["source_id"] for v in values}) != 1:
        raise ValueError(f"{what} cites more than one lecture")


def check_question(q, sentences, claims):
    _ids_ok(q["at"], sentences, "series question")
    if q["existing_claim"] and q["existing_claim"] not in claims:
        raise ValueError(f"series question cites unknown Claim {q['existing_claim']}")
    ids = [p["id"] for p in q["parts"]]
    if not q["statement"].strip() or not ids or len(set(ids)) != len(ids) \
            or any(not p["statement"].strip() for p in q["parts"]):
        raise ValueError("series question needs a statement and distinct parts")


def check_answers(a, question, sentences, claims):
    parts = [p["id"] for p in question["parts"]]
    if sorted(x["part"] for x in a["answers"]) != sorted(parts):
        raise ValueError(f"need exactly one answer per part {parts}")
    for x in a["answers"] + a["refutations"]:
        name = x.get("id") or x["part"]
        if x["existing_claim"] and x["existing_claim"] not in claims:
            raise ValueError(f"{name} reuses unknown Claim {x['existing_claim']}")
        if not x["statement"].strip():
            raise ValueError(f"{name} needs a statement")
        _ids_ok(x["at"], sentences, name)
        _one_lecture(x["at"], sentences, name)
    rids = [r["id"] for r in a["refutations"]]
    if len(set(rids)) != len(rids) or any(r in parts or not r.strip() for r in rids):
        raise ValueError("refutation ids must be distinct and not part ids")
    for r in a["refutations"]:
        if r["supports"] not in parts or not r["reason"].strip():
            raise ValueError(f"{r['id']} must support one part with a reason")
    for g in a["gaps"]:
        _ids_ok(g["at"], sentences, "gap")


def series_nodes(question, answers):
    """A1 answers P1, A2 answers P2 ...; R1 ... as written by step 2."""
    nodes = {}
    for i, p in enumerate(question["parts"], 1):
        x = next(x for x in answers["answers"] if x["part"] == p["id"])
        nodes[f"A{i}"] = dict(kind="answer", part=p["id"], existing_claim=x["existing_claim"],
                              statement=x["statement"], at=x["at"])
    for r in answers["refutations"]:
        nodes[r["id"]] = dict(kind="refutation", existing_claim=r["existing_claim"],
                              statement=r["statement"], at=r["at"])
    return nodes


def check_places(p, nodes, sentences, claims, question):
    tops = {k for k, c in claims.items() if c.get("top")}
    reused = {n["existing_claim"] for n in nodes.values() if n["existing_claim"]} | {question["existing_claim"]}
    wanted = tops - reused
    ids = [x["id"] for x in p["places"]]
    if len(ids) != len(set(ids)) or set(ids) - reused != wanted:
        raise ValueError(f"every top-level unit Claim needs one place; missing {sorted(wanted - set(ids))[:8]}, "
                         f"not top-level {sorted(set(ids) - tops)[:8]}")
    for x in p["places"]:
        if x["id"] in reused:
            continue
        if bool(x["to"]) == bool(x["stays"]):
            raise ValueError(f"{x['id']} needs either a series target or a reason to stay, not both")
        if x["to"] and x["to"] not in nodes:
            raise ValueError(f"{x['id']} points to unknown series node {x['to']}")
        if not x["reason"].strip():
            raise ValueError(f"{x['id']} needs a reason")
        _ids_ok(x["at"], sentences, x["id"])


def _step(root, name, ports, content, schema, prompt, check, unchanged):
    """One narrow call; a reply the program rejects is retried once with the error."""
    error = None
    for attempt in (1, 2):
        folder = root / name / f"attempt-{attempt}"
        reply = creation.call(folder, ports, f"creation_series_{name}",
                              content if error is None else {**content, "previous_error": error},
                              schema, prompt, unchanged)
        try:
            check(reply)
            artifacts.save(root / name / "accepted.json", reply)
            return reply
        except ValueError as exc:
            error = str(exc)
            artifacts.save(folder / "rejected.json", {"error": error})
    raise ValueError(f"series {name} rejected twice: {error}")


def assemble(question, answers, places, nodes, claims):
    edges = []
    for key, n in nodes.items():
        if n["kind"] == "answer":
            part = next(p for p in question["parts"] if p["id"] == n["part"])
            edges.append(dict(from_id=key, to_id="Q", relation="answers", reason=part["statement"],
                              at=n["at"], attribution="editorial"))
    for r in answers["refutations"]:
        target = next(k for k, n in nodes.items() if n.get("part") == r["supports"])
        edges.append(dict(from_id=r["id"], to_id=target, relation="supports", reason=r["reason"],
                          at=r["at"], attribution=r["attribution"]))
    for x in places["places"]:
        if x["to"]:
            edges.append(dict(from_id=x["id"], to_id=x["to"], relation="supports", reason=x["reason"],
                              at=x["at"], attribution=x["attribution"]))
    support = {k: ({claims[n["existing_claim"]]["unit"]} if n["existing_claim"] else set()) for k, n in nodes.items()}
    for e in edges:
        if e["from_id"] in claims and e["to_id"] in support:
            support[e["to_id"]].add(claims[e["from_id"]]["unit"])
    warnings = [f"{k} is supported by {len(u)} unit(s)" for k, u in support.items() if len(u) < 2]
    return edges, warnings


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

        base = {"series": seg.get("series", series_dir.name), "units": units}
        open_rows, open_sentences = opening(series_dir, seg)
        sentences = {**open_sentences, **sentences}
        # Step 1 reads the opening itself; Claims only as statements, so it fits one request.
        brief = [{"unit": u["unit"], "title": u["title"],
                  "claims": [{"id": c["id"], "statement": c["statement"]} for c in u["claims"]]} for u in units]
        question = _step(root, "question", ports, {"series": base["series"], "units": brief, "opening": open_rows},
                         QUESTION, QUESTION_PROMPT,
                         lambda r: check_question(r, sentences, claims), unchanged)
        answers = _step(root, "answers", ports, {**base, "question": question}, ANSWERS, ANSWERS_PROMPT,
                        lambda r: check_answers(r, question, sentences, claims), unchanged)
        nodes = series_nodes(question, answers)
        places = _step(root, "places", ports, {**base, "question": question, "series": nodes},
                       PLACES, PLACES_PROMPT,
                       lambda r: check_places(r, nodes, sentences, claims, question), unchanged)
        edges, warnings = assemble(question, answers, places, nodes, claims)
        cited = sorted({s for part in [question["at"]] + [n["at"] for n in nodes.values()]
                        + [e["at"] for e in edges] for s in part})
        result = dict(version=VERSION, status="candidate", series=series_dir.name, unit_sha256=shas,
                      model=ports.identity["gpt"], question=question, series_claims=nodes, edges=edges,
                      unit_claim_places=places["places"], gaps=answers["gaps"], warnings=warnings,
                      unit_claims={k: {"statement": claims[k]["statement"], "unit": claims[k]["unit"]}
                                   for k in sorted({e["from_id"] for e in edges} & set(claims))},
                      sentences={x: sentences[x] for x in cited}, production_writes=0)
        artifacts.save(root / "series-argument.json", result)
        return dict(status="candidate", path=str(root / "series-argument.json"),
                    series_claims=len(nodes), edges=len(edges), warnings=warnings)
