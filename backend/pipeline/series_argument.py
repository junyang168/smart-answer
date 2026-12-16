"""Find the Claims that span units of one series and link the unit Claims to them (#889).

Design: docs/wang-knowledge-platform/10-extraction/series_argument_design.md.
Narrow steps, each saved before the next reads it, in the order a person works:
1. GPT: the question the series answers, and its parts (reads the first lecture's opening);
2a. GPT: for each part, the Claim where he states the answer;
2b. GPT: the views he refutes to reach those answers;
3a. Jev: ranks every top-level unit Claim against every answer and refutation (decides nothing);
3b. GPT, one unit at a time: each Claim picks one of its top candidates, or stays in its unit.
The program checks every endpoint and sentence before anything is saved.

A theme argument (#913, series_theme_design.md section 5) runs the same steps on the member units of one theme
found by series_theme; its question and parts come from the theme, so step 1 is not called.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline.claim_unit_argument import DIGRESSION_RULE, SPEAKER_RULE

VERSION = "series_argument_candidate_v3"
TEXT = {"type": "string"}
IDS = creation.array(TEXT)
ATTRIBUTION = {"type": "string", "enum": ["explicit", "editorial"]}
# Where a top-level unit Claim goes when it does not support the series.
STAYS = ["reading_method", "application", "side_topic", "unit_only", "represented", "broader"]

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
    "gaps": creation.array(creation.object_schema({"description": TEXT, "at": IDS}))})
ANSWERS_PROMPT = (
    "你是系列讲课的论证整理者。系列问题及其各部分已经定好，见question。这一步只回答："
    "每一部分，教授在哪里亲口归结了答案。answers每部分一条：找他归结这一部分答案的Claim，"
    "existing_claim填编号、statement照抄、at填它的句子；若他的归结句不在任何一条Claim里，existing_claim留空，"
    "照他的归结句写陈述，at填那几句，全部出自同一讲。选他最完整、最直接回答这一部分的那一次归结；"
    "问题由几个分句组成时（例如是否如此、因而是否那样），选同时回答各个分句的那一次，不选只答其中一句的；"
    "他对这一部分的回答若分在两处讲、各讲一面（例：一处讲这是哪一种约，一处讲这约就是哪段经文的约），一条讲不全，"
    "这一部分可以列两条，各写各的Claim，最多两条；一条能讲全，就只列一条。"
    "不要列理由，不要列他反驳的看法，那是后面的步骤。找不到他的归结，就在gaps说明，不要编。"
) + COMMON

REFUTATIONS = creation.schema("series_refutations", {
    "refutations": creation.array(creation.object_schema({
        "id": TEXT, "positions": IDS, "existing_claim": TEXT, "statement": TEXT, "at": IDS,
        "supports": TEXT, "reason": TEXT, "attribution": ATTRIBUTION}))})
REFUTATIONS_PROMPT = (
    "你是系列讲课的论证整理者。系列问题和各部分的答案已经定好，见question与answers。"
    "positions是各单元记下的、教授转述并反对的对方看法，编号形如U03/N1，每条附单元里反驳它的Claim（refuted_by）。"
    "这一步只回答：为了得出这些答案，他反驳了哪些对方看法。不同单元里讲的是同一个看法，合成一条；"
    "与系列问题无关的看法（例如另一个题目上的批评、故事里人物的话）不列。每条编号R1、R2，"
    "positions列它合并的那些看法编号；陈述写成他的否定（「某说法错了」），不要写成他的某一条理由。"
    "existing_claim填refuted_by里否定得最完整的那条Claim，statement照抄、at填它的句子；"
    "没有合适的Claim时existing_claim留空，照他的话写，at全部出自同一讲。"
    "supports填它支持的那一部分的编号（P1等），reason说明推翻这个看法怎样支持那个答案。"
    "教授亲口把反驳连到答案上标explicit，你读出的标editorial。"
) + COMMON

THEME_PARTS = creation.schema("series_theme_parts", {
    "parts": creation.array(creation.object_schema({"id": TEXT, "statement": TEXT}))})
THEME_PARTS_PROMPT = (
    "你是系列讲课的论证整理者。几个单元共同回答的问题已经定好，见question，它是教授自己的问话，sentences是他说这句话的原句。"
    "这一步只回答：这句问话由哪几部分组成。按他问话里的分句来分，每个分句问的东西一部分，编号P1、P2，statement写成一个问题；"
    "他问的若是某句经文是什么意思，而那句经文由几个短语组成（例如用逗号分开），每个短语问的东西是一部分，不要整句当成一部分。"
    "确实只有一个分句、一个短语，才列一条。不要加他没有问的部分，不要把某个单元的话题或另一个问题当成一部分，不要回答问题。"
) + COMMON

# Step 3a. Jev ranks; it decides nothing (owner 2026-11-17). Cookbook shape: one positive Noul per
# candidate with explicit true/false criteria, read step by step.
SUPPORT_NOUL = {
    "instructions": "`claim` 是教授在一個單元裡的判斷，`his_words` 是他作出這個判斷的原話；`target` 是整個系列的一個答案"
                    "或一個被他反駁的看法。一步步讀：claim 證明了 target 的一部分嗎？只因講到同一節經文、用了同一個詞，不算。",
    "criteria": {"true": "claim 是 target 的理由、證據或其中一部分：成立的話，target 更站得住",
                 "false": "claim 與 target 無關，或只是話題相近、同一段經文，或是讀經方法、生活應用、旁支"}}
TOP = 2  # candidates each Claim carries to the GPT decision

PLACES = creation.schema("series_places", {
    "places": creation.array(creation.object_schema({
        "id": TEXT, "to": TEXT, "stays": {"type": "string", "enum": ["", *STAYS]},
        "reason": TEXT, "at": IDS, "attribution": ATTRIBUTION}))})
PLACES_PROMPT = (
    "你是系列讲课的论证整理者。输入是一个单元的Claim，每条带它的原句和两个候选：它可能支持的系列答案或反驳。"
    "逐条回答，一条不漏：它支持哪一个候选，还是留在单元里。to填你选的候选编号，只能从它自己的候选里选；"
    "两个都不支持，to留空，stays填它为什么留在单元：reading_method读经方法，application生活应用，side_topic旁支，"
    "unit_only本单元自己的判断，represented是本单元另一条更概括的Claim已经代表它连上去了，"
    "broader是它比候选更概括、候选反而是它的理由之一（这时不要把它连到候选下面，方向会反）。"
    "原则是保持论证的条理：论证自顶向下，读者从答案往下应看到几条分明的理由。连上去的应是本单元这一步最概括的Claim；"
    "同一单元里几条若是不同的理由，可以都连；若只是同一个理由的不同说法或细节，只连最概括的一条，其余标represented，"
    "reason写由哪一条代表。already_linked列本单元已经连上去的节点，只有你的Claim是另一条理由时才再连同一个节点。直接回答问题某一部分的Claim，即使带着劝勉语气，也算支持那个答案。"
    "只因讲到同一节经文、用了同一个词或录音相邻，不算支持。reason说清它证明了那个候选的哪一部分；"
    "at列能证实这一点的句子。教授亲口把这一步连到答案上标explicit，你读出的标editorial。"
    "留在单元的，reason写一句理由，at填它自己的句子。"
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


def load_series(series_dir: Path, only=None):
    """Every unit's Claims and the sentences they were made in, keyed U03#41; ``only`` limits it to those units."""
    seg = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))
    units, sentences, claims, shas, positions = [], {}, {}, {}, {}
    for row in seg["units"]:
        if only is not None and row["unit_id"] not in only:
            continue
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
        # The opposing views the unit recorded, with the unit's own refutes edges (step 2b reads these).
        for nid, node in data["nodes"].items():
            if node["kind"] != "position":
                continue
            ids = [f"{uid}#{i}" for i in node["at"]]
            for i, sid in zip(node["at"], ids):
                r = rows[i - 1]
                sentences.setdefault(sid, dict(unit=uid, source_id=r["source_id"], paragraph=r["paragraph"],
                                               paragraph_id=r.get("paragraph_id"), start_ms=r.get("start_ms"),
                                               text=r["text"]))
            refuted_by = [dict(claim=f"{uid}/{e['from_id']}", reason=e["reason"],
                               at=[f"{uid}#{i}" for i in e["at"]], attribution=e.get("attribution", "editorial"))
                          for e in data["edges"] if e["to_id"] == nid and e["relation"] == "refutes"
                          and f"{uid}/{e['from_id']}" in claims]
            for x in refuted_by:
                for i in x["at"]:
                    k = int(i.split("#")[1])
                    r = rows[k - 1]
                    sentences.setdefault(i, dict(unit=uid, source_id=r["source_id"], paragraph=r["paragraph"],
                                                 paragraph_id=r.get("paragraph_id"), start_ms=r.get("start_ms"),
                                                 text=r["text"]))
            positions[f"{uid}/{nid}"] = dict(unit=uid, statement=node["statement"], at=ids, refuted_by=refuted_by)
        inner = [[f"{uid}/{e['from_id']}", e["relation"], f"{uid}/{e['to_id']}"] for e in data["edges"]
                 if f"{uid}/{e['from_id']}" in claims and f"{uid}/{e['to_id']}" in claims]
        for q in data.get("question_states", []):
            if q["state"] != "answered" and q["question_id"] in data["nodes"]:
                opened.append({"statement": data["nodes"][q["question_id"]]["statement"], "remaining": q["remaining"]})
        lectures = sorted({r["source_id"] for r in rows})
        units.append({"unit": uid, "title": row.get("title", uid), "lectures": lectures,
                      "claims": unit_claims, "claim_edges": inner, "open_questions": opened})
    return seg, units, sentences, claims, shas, positions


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


def _own_words(x, sentences, claims, name):
    if x["existing_claim"] and x["existing_claim"] not in claims:
        raise ValueError(f"{name} reuses unknown Claim {x['existing_claim']}")
    if not x["statement"].strip():
        raise ValueError(f"{name} needs a statement")
    _ids_ok(x["at"], sentences, name)
    _one_lecture(x["at"], sentences, name)


def check_answers(a, question, sentences, claims):
    parts = [p["id"] for p in question["parts"]]
    got = [x["part"] for x in a["answers"]]
    gap_text = " ".join(str(g.get("description") or "") for g in a.get("gaps") or [])
    unexplained_missing = [p for p in parts if p not in set(got) and p not in gap_text]
    if (
        not got
        or not set(got).issubset(set(parts))
        or unexplained_missing
        or any(got.count(p) > 2 for p in parts)
    ):
        raise ValueError(
            f"need one answer per part {parts} (or record an explicit gap mentioning any unanswered part), two at most when he states it in two places"
        )
    used = [x["existing_claim"] for x in a["answers"] if x["existing_claim"]]
    if len(used) != len(set(used)):
        raise ValueError("two answers reuse the same Claim")
    for x in a["answers"]:
        _own_words(x, sentences, claims, x["part"])
    for g in a["gaps"]:
        _ids_ok(g["at"], sentences, "gap")


def check_refutations(r, question, sentences, claims, positions, answers=None):
    parts = [p["id"] for p in question["parts"]]
    used = [p for x in r["refutations"] for p in x["positions"]]
    if not all(x["positions"] for x in r["refutations"]) or len(used) != len(set(used)) \
            or any(p not in positions for p in used):
        raise ValueError("each refutation merges one or more recorded views, each view in at most one refutation")
    ids = [x["id"] for x in r["refutations"]]
    if len(set(ids)) != len(ids) or any(not i.strip() or i in parts or i.startswith("A") for i in ids):
        raise ValueError("refutation ids must be distinct, not part or answer ids")
    answered = {x["existing_claim"] for x in (answers or {}).get("answers", []) if x["existing_claim"]}
    reused = [x["existing_claim"] for x in r["refutations"] if x["existing_claim"]]
    if len(set(reused)) != len(reused) or answered & set(reused):
        raise ValueError(f"a Claim can be one series node only; already an answer or another refutation: "
                         f"{sorted((answered & set(reused)) | {c for c in reused if reused.count(c) > 1})}")
    for x in r["refutations"]:
        _own_words(x, sentences, claims, x["id"])
        if x["supports"] not in parts or not x["reason"].strip():
            raise ValueError(f"{x['id']} must support one part with a reason")


def series_nodes(question, answers, refutations):
    """A1, A2 ... in part order (a part he answers in two places has two); R1 ... as step 2b wrote them."""
    nodes = {}
    ordered = [x for p in question["parts"] for x in answers["answers"] if x["part"] == p["id"]]
    for i, x in enumerate(ordered, 1):
        nodes[f"A{i}"] = dict(kind="answer", part=x["part"], existing_claim=x["existing_claim"],
                              statement=x["statement"], at=x["at"])
    for r in refutations["refutations"]:
        nodes[r["id"]] = dict(kind="refutation", existing_claim=r["existing_claim"],
                              statement=r["statement"], at=r["at"])
    return nodes


def to_place(claims, nodes, question):
    """Top-level unit Claims that are not already a series node or the question."""
    reused = {n["existing_claim"] for n in nodes.values() if n["existing_claim"]} | {question["existing_claim"]}
    return sorted(k for k, c in claims.items() if c.get("top") and k not in reused)


def rank(root, ports, wanted, claims, sentences, nodes, noul=None):
    """Jev: P(claim supports target) for every target; each Claim keeps its TOP candidates.

    ``noul`` is the question put to Jev; the default asks whether the Claim supports a series answer or refutation."""
    from backend.pipeline import claim_flash_common as f
    noul = noul or SUPPORT_NOUL
    keys = list(nodes)
    scores = {}
    for cid in wanted:
        state = {"claim": claims[cid]["statement"],
                 "his_words": "".join(sentences[x]["text"] for x in claims[cid]["at"]),
                 "targets": {f"T{i}": nodes[k]["statement"] for i, k in enumerate(keys)}}
        questions = {f"T{i}": {"type": "noul", **{**noul, "instructions":
                     noul["instructions"] + f"這裡的 target 是 `targets.T{i}`。"}} for i in range(len(keys))}
        reply = f.jev(Path(root) / "rank", ports, state, questions)
        scores[cid] = {keys[i]: round(reply[f"T{i}"], 3) for i in range(len(keys))}
    return scores


def check_places(p, cands, sentences, taken=()):
    ids = [x["id"] for x in p["places"]]
    if len(ids) != len(set(ids)) or set(ids) != set(cands):
        raise ValueError(f"every Claim needs one place; missing {sorted(set(cands) - set(ids))}, "
                         f"not asked {sorted(set(ids) - set(cands))}")
    for x in p["places"]:
        if bool(x["to"]) == bool(x["stays"]):
            raise ValueError(f"{x['id']} needs either a candidate or a reason to stay, not both")
        if x["to"] and x["to"] not in cands[x["id"]]:
            raise ValueError(f"{x['id']} chose {x['to']}, which is not one of its candidates {cands[x['id']]}")
    # Several Claims of one unit may support one node when they are different reasons (owner
    # 2026-11-29: 「一个单元连一条不是绝对的……原则是保持论证层的条理」); the prompt asks for it.
        if not x["reason"].strip():
            raise ValueError(f"{x['id']} needs a reason")
        _ids_ok(x["at"], sentences, x["id"])


def _step(root, name, ports, content, schema, prompt, check, unchanged):
    """One narrow call; a reply the program rejects is retried once with the error."""
    error = None
    for attempt in (1, 2):
        folder = root / name / f"attempt-{attempt}"
        reply = creation.call(folder, ports, f"creation_series_{name.split('/')[0]}",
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


def assemble(question, refutations, places, nodes, claims):
    edges = []
    for key, n in nodes.items():
        if n["kind"] == "answer":
            part = next(p for p in question["parts"] if p["id"] == n["part"])
            edges.append(dict(from_id=key, to_id="Q", relation="answers", reason=part["statement"],
                              at=n["at"], attribution="editorial"))
    for r in refutations["refutations"]:
        target = next(k for k, n in nodes.items() if n.get("part") == r["supports"])
        edges.append(dict(from_id=r["id"], to_id=target, relation="supports", reason=r["reason"],
                          at=r["at"], attribution=r["attribution"]))
    for x in places:
        if x["to"]:
            edges.append(dict(from_id=x["id"], to_id=x["to"], relation="supports", reason=x["reason"],
                              at=x["at"], attribution=x["attribution"]))
    support = {k: ({claims[n["existing_claim"]]["unit"]} if n["existing_claim"] else set()) for k, n in nodes.items()}
    for e in edges:
        if e["from_id"] in claims and e["to_id"] in support:
            support[e["to_id"]].add(claims[e["from_id"]]["unit"])
    warnings = [f"{k} is supported by {len(u)} unit(s)" for k, u in support.items() if len(u) < 2]
    return edges, warnings


def demote(nodes, edges, claims):
    """A refutation only one unit supports is not cross-unit: drop the node and let its own
    unit Claim link straight to the answer it supported, with the same reason."""
    support = {k: ({claims[n["existing_claim"]]["unit"]} if n["existing_claim"] else set()) for k, n in nodes.items()}
    for e in edges:
        if e["from_id"] in claims and e["to_id"] in support:
            support[e["to_id"]].add(claims[e["from_id"]]["unit"])
    gone = {k for k, n in nodes.items() if n["kind"] == "refutation" and len(support[k]) < 2 and n["existing_claim"]}
    out, demoted = [], []
    for e in edges:
        if e["from_id"] in gone:
            demoted.append(e["from_id"])
            out.append({**e, "from_id": nodes[e["from_id"]]["existing_claim"]})
        elif e["to_id"] in gone:
            continue  # a Claim of the same unit; the unit page still shows it
        else:
            out.append(e)
    return {k: n for k, n in nodes.items() if k not in gone}, out, sorted(demoted)


def theme_question(theme, theme_sentences, parts):
    """The question of a theme argument: his question from the theme, split into the parts his wording asks."""
    q = theme["question"]
    at = list(q.get("at") or [])
    if not at:
        # Editorial theme questions have no single ref sentence; ground on member units' anchor sentences.
        at = list(dict.fromkeys(m["at"][0] for m in theme.get("members", []) if m.get("at")))
    return ({"existing_claim": "", "statement": q["statement"], "at": at, "parts": parts},
            {x: theme_sentences[x] for x in at if x in theme_sentences})


def check_parts(r):
    ids = [p["id"] for p in r["parts"]]
    if not ids or ids != [f"P{i}" for i in range(1, len(ids) + 1)] or any(not p["statement"].strip() for p in r["parts"]):
        raise ValueError("parts must be P1, P2 ... in order, each a question")


def run(series_dir, root, ports, theme=None):
    """``theme``: one theme of themes.json plus its ``sentences``; None for the whole series."""
    series_dir, root = Path(series_dir), Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "series-argument.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        only = {m["unit"] for m in theme["theme"]["members"]} if theme else None
        seg, units, sentences, claims, shas, positions = load_series(series_dir, only)

        def unchanged():
            for uid, sha in shas.items():
                if _sha(series_dir / "units" / uid / "unit-argument.json") != sha:
                    raise ValueError(f"unit {uid} changed during the series argument run")

        base = {"series": seg.get("series", series_dir.name), "units": units}
        member_claim_ids = (
            {cid for m in theme["theme"].get("members", []) for cid in m.get("claims", [])}
            if theme
            else set()
        )

        def _fit_base(extra_bytes: int = 24000) -> dict:
            if len(json.dumps(base, ensure_ascii=False).encode()) + extra_bytes <= creation.f.GPT_BYTES:
                return base
            compact_units = [
                {
                    **u,
                    "claims": [
                        c for c in u["claims"]
                        if claims[c["id"]].get("top") or c["id"] in member_claim_ids
                    ],
                    "claim_edges": [],
                }
                for u in units
            ]
            return {"series": base["series"], "units": compact_units}
        if theme:
            # Parts follow the clauses of his question (owner 2026-11-30), not the sub-themes it was merged from.
            tq = theme["theme"]["question"]
            q_at = list(tq.get("at") or [])
            if not q_at:
                q_at = list(dict.fromkeys(m["at"][0] for m in theme["theme"].get("members", []) if m.get("at")))
            parts = _step(root, "question", ports,
                          {"question": tq["statement"],
                           "sentences": [[x, theme["sentences"][x]["text"]] for x in q_at if x in theme["sentences"]]},
                          THEME_PARTS, THEME_PARTS_PROMPT, check_parts, unchanged)["parts"]
            question, q_sentences = theme_question(theme["theme"], theme["sentences"], parts)
            sentences = {**q_sentences, **sentences}
            check_question(question, sentences, claims)
        else:
            # Step 1 reads the opening itself; Claims only as statements, so it fits one request.
            open_rows, open_sentences = opening(series_dir, seg)
            sentences = {**open_sentences, **sentences}
            brief = [{"unit": u["unit"], "title": u["title"],
                      "claims": [{"id": c["id"], "statement": c["statement"]} for c in u["claims"]]} for u in units]
            question = _step(root, "question", ports, {"series": base["series"], "units": brief, "opening": open_rows},
                             QUESTION, QUESTION_PROMPT, lambda r: check_question(r, sentences, claims), unchanged)
        # Step 2a: the answer to each part; 2b: the views he refutes to reach them.
        fitted_base = _fit_base()
        answers = _step(root, "answers", ports, {**fitted_base, "question": question}, ANSWERS, ANSWERS_PROMPT,
                        lambda r: check_answers(r, question, sentences, claims), unchanged)
        views = [{"id": k, "statement": v["statement"], "sentences": [[x, sentences[x]["text"]] for x in v["at"]],
                  "refuted_by": [{"claim": b["claim"], "statement": claims[b["claim"]]["statement"],
                                  "sentences": [[x, sentences[x]["text"]] for x in claims[b["claim"]]["at"]]}
                                 for b in v["refuted_by"]]} for k, v in positions.items()]
        ref_extra = len(json.dumps({"question": question, "answers": answers["answers"], "positions": views}, ensure_ascii=False).encode()) + 24000
        refutations = _step(root, "refutations", ports,
                            {**_fit_base(ref_extra), "question": question, "answers": answers["answers"], "positions": views},
                            REFUTATIONS, REFUTATIONS_PROMPT,
                            lambda r: check_refutations(r, question, sentences, claims, positions, answers), unchanged)
        nodes = series_nodes(question, answers, refutations)
        # Step 3a: Jev ranks every top-level Claim against every node; 3b: GPT decides one unit at a time.
        # A Claim the unit already records as refuting a merged view goes under that refutation
        # without another model call; the unit's own edge is the reason.
        # Only when it is that unit's single such Claim; several go to step 3b to pick one.
        auto = []
        reused = {n["existing_claim"] for n in nodes.values() if n["existing_claim"]} | {question["existing_claim"]}
        for r in refutations["refutations"]:
            own = {claims[nodes[r["id"]]["existing_claim"]]["unit"]} if nodes[r["id"]]["existing_claim"] else set()
            by_unit = {}
            for pid in r["positions"]:
                for b in positions[pid]["refuted_by"]:
                    if claims[b["claim"]].get("top") and b["claim"] not in reused:
                        by_unit.setdefault(claims[b["claim"]]["unit"], {})[b["claim"]] = b
            for unit, found in by_unit.items():
                if len(found) == 1 and unit not in own and next(iter(found)) not in {x["id"] for x in auto}:
                    b = next(iter(found.values()))
                    auto.append(dict(id=b["claim"], to=r["id"], stays="", reason=b["reason"],
                                     at=b["at"], attribution="explicit" if b["attribution"] == "explicit" else "editorial",
                                     by="unit refutes edge"))
        wanted = [c for c in to_place(claims, nodes, question) if c not in {x["id"] for x in auto}]
        scores = rank(root, ports, wanted, claims, sentences, nodes)
        artifacts.save(root / "rank" / "scores.json", scores)
        places = list(auto)
        for u in units:
            cands = {c: [k for k, _ in sorted(scores[c].items(), key=lambda kv: -kv[1])[:TOP]]
                     for c in wanted if claims[c]["unit"] == u["unit"]}
            if not cands:
                continue
            content = {"unit": u["unit"], "title": u["title"], "claims": [
                {"id": c, "statement": claims[c]["statement"],
                 "sentences": [[x, sentences[x]["text"]] for x in claims[c]["at"]],
                 "candidates": [{"id": k, "statement": nodes[k]["statement"]} for k in cands[c]]} for c in cands],
                "question": question["statement"]}
            taken = [x["to"] for x in auto if claims[x["id"]]["unit"] == u["unit"]] + [
                k for k, n in nodes.items() if n["existing_claim"] and claims[n["existing_claim"]]["unit"] == u["unit"]]
            reply = _step(root, f"places/{u['unit']}", ports, {**content, "already_linked": taken}, PLACES, PLACES_PROMPT,
                          lambda r, cands=cands, taken=taken: check_places(r, cands, sentences, taken), unchanged)
            places += reply["places"]
        edges, warnings = assemble(question, refutations, places, nodes, claims)
        nodes, edges, demoted = demote(nodes, edges, claims)
        units_of = {k: ({claims[n["existing_claim"]]["unit"]} if n["existing_claim"] else set()) for k, n in nodes.items()}
        for e in edges:
            if e["from_id"] in claims and e["to_id"] in units_of:
                units_of[e["to_id"]].add(claims[e["from_id"]]["unit"])
        warnings = [f"{k} is supported by {len(u)} unit(s)" for k, u in units_of.items() if len(u) < 2]
        cited = sorted({x for part in [question["at"]] + [n["at"] for n in nodes.values()]
                        + [e["at"] for e in edges] for x in part})
        result = dict(version=VERSION, status="candidate", series=series_dir.name, unit_sha256=shas,
                      model=ports.identity, question=question, series_claims=nodes, edges=edges,
                      unit_claim_places=places, jev_scores=scores, gaps=answers["gaps"], warnings=warnings,
                      demoted_refutations=demoted,
                      unit_claims={k: {"statement": claims[k]["statement"], "unit": claims[k]["unit"]}
                                   for k in sorted({e["from_id"] for e in edges} & set(claims))},
                      sentences={x: sentences[x] for x in cited}, production_writes=0)
        if theme:
            t = theme["theme"]
            result["theme"] = dict(id=t["id"], source=t["question"]["source"], ref=t["question"]["ref"],
                                   units=[m["unit"] for m in t["members"]],
                                   parts=[{"id": p["id"], "question": p["question"]["statement"], "units": p["units"]}
                                          for p in t.get("parts") or []],
                                   themes_sha256=theme["themes_sha256"])
        artifacts.save(root / "series-argument.json", result)
        return dict(status="candidate", path=str(root / "series-argument.json"),
                    series_claims=len(nodes), edges=len(edges), warnings=warnings)


def run_theme(series_dir, theme_id, root, ports):
    """The argument of one theme in ``<series dir>/themes/themes.json`` (#913)."""
    series_dir = Path(series_dir)
    path = series_dir / "themes" / "themes.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    theme = next((t for t in data["themes"] if t["id"] == theme_id), None)
    if theme is None:
        raise ValueError(f"{theme_id} is not a theme in {path}")
    return run(series_dir, root, ports,
               theme={"theme": theme, "sentences": data["sentences"], "themes_sha256": _sha(path)})
