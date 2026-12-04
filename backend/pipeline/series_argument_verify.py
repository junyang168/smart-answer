"""Check every series edge against his words (#889, series_argument_design.md section 4).

GPT judges every edge once; the edges it does not pass go to Claude (Opus), the final judge.
Series nodes that reuse a unit Claim were already checked by the unit's fidelity run; a node
written fresh from his words would need that check too, and is reported if present.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline.claim_unit_argument import SPEAKER_RULE

VERDICTS = ["holds", "weak", "wrong"]
ITEMS = {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {"items": {
    "type": "array", "items": {"type": "object", "additionalProperties": False,
                               "required": ["edge_id", "verdict", "attribution_ok", "detail"], "properties": {
        "edge_id": {"type": "string"}, "verdict": {"type": "string", "enum": VERDICTS},
        "attribution_ok": {"type": "boolean"}, "detail": {"type": "string"}}}}}}
CONTRACT = {"name": "series_edge_check", "strict": True, "schema": ITEMS}
INSTRUCTION = (
    "每一项是系列论证里的一条边：from 支持（或回答）to，reason 是整理者写的理由，his_words 是边所引的教授原话，"
    "from_words 是 from 自己的原话。逐项判断：照他的话，from 确实是 to 的理由、证据或回答吗？"
    "holds：成立，reason 说的推论他讲得出来；weak：方向对，但 reason 夸大、窄化或换了推论；"
    "wrong：from 不支持 to，只是话题相近、同一段经文，或说反了。"
    "attribution 为 explicit 时，他必须亲口把这两者连起来（「所以」「這就是為什麼」等，或明说这一点证明那一点）；"
    "他没有亲口连，attribution_ok 填 false。attribution 为 editorial 时 attribution_ok 填 true。"
    "detail 写一句理由，引他的一句原话。不用外部资料。"
) + SPEAKER_RULE


def edge_key(e):
    """An edge whose ends, reason and cited sentences are unchanged keeps its verdict.
    Attribution is left out: the relabel below is reapplied from the same verdict."""
    return hashlib.sha256(json.dumps([e["from_id"], e["to_id"], e["relation"], e["reason"], sorted(e["at"])],
                                     ensure_ascii=False).encode()).hexdigest()


def rows(series):
    nodes, units, sentences = series["series_claims"], series["unit_claims"], series["sentences"]

    def statement(key):
        if key == "Q":
            return series["question"]["statement"]
        return (nodes.get(key) or units.get(key))["statement"]

    def own_words(key):
        node = nodes.get(key)
        if node:
            return "".join(sentences[x]["text"] for x in node["at"] if x in sentences)
        return ""

    out = []
    for i, e in enumerate(series["edges"], 1):
        out.append({"edge_id": f"E{i:02d}", "key": edge_key(e), "from": e["from_id"], "to": e["to_id"], "relation": e["relation"],
                    "from_statement": statement(e["from_id"]), "to_statement": statement(e["to_id"]),
                    "reason": e["reason"], "attribution": e["attribution"],
                    "his_words": "".join(sentences[x]["text"] for x in e["at"] if x in sentences),
                    "from_words": own_words(e["from_id"])})
    return out


def gpt_check(items, root, ports):
    return creation.call(Path(root) / "gpt-check", ports, "series_edge_check", {"edges": items},
                         CONTRACT, INSTRUCTION, lambda: None)["items"]


def opus_check(items, root, client):
    user = json.dumps({"edges": items}, ensure_ascii=False, sort_keys=True)
    key = hashlib.sha256((INSTRUCTION + user + client.model).encode()).hexdigest()
    folder = Path(root) / "claude" / key
    if (folder / "reply.json").exists():
        return json.loads((folder / "reply.json").read_text())["items"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "request.json").write_text(json.dumps({"system": INSTRUCTION, "user": user}, ensure_ascii=False))
    client.call_artifacts = folder / "transport"
    reply = client.generate_json(INSTRUCTION, user, ITEMS)
    (folder / "reply.json").write_text(json.dumps(reply, ensure_ascii=False, indent=1))
    return reply["items"]


def report(items, gpt, opus):
    by_gpt = {x["edge_id"]: x for x in gpt}
    by_opus = {x["edge_id"]: x for x in opus}
    if set(by_gpt) != {x["edge_id"] for x in items}:
        raise ValueError("GPT left edges unanswered")
    out = []
    for x in items:
        g = by_gpt[x["edge_id"]]
        final = by_opus.get(x["edge_id"], g)
        out.append({**{k: x[k] for k in ("edge_id", "key", "from", "to", "attribution")},
                    "gpt": {k: g[k] for k in ("verdict", "attribution_ok", "detail")},
                    "final": {k: final[k] for k in ("verdict", "attribution_ok", "detail")},
                    "judge": "claude" if x["edge_id"] in by_opus else "gpt"})
    return {"edges": len(out), "holds": sum(r["final"]["verdict"] == "holds" for r in out),
            "weak": [r for r in out if r["final"]["verdict"] == "weak"],
            "wrong": [r for r in out if r["final"]["verdict"] == "wrong"],
            "attribution_wrong": [r for r in out if not r["final"]["attribution_ok"]],
            "all": out}


def relabel_attribution(series, result):
    by_id = {r["edge_id"]: r for r in result["all"]}
    changes = []
    for i, e in enumerate(series["edges"], 1):
        r = by_id[f"E{i:02d}"]
        if e["attribution"] == "explicit" and not r["final"]["attribution_ok"]:
            e["attribution"] = "editorial"
            changes.append({"edge_id": r["edge_id"], "from": e["from_id"], "to": e["to_id"],
                            "before": "explicit", "after": "editorial", "judge": r["judge"]})
    return changes


def main():
    from dotenv import load_dotenv
    from backend.pipeline.claim_refresh import Models
    from backend.pipeline.codex_subscription_client import CodexSubscriptionClient
    from backend.pipeline.argument_fidelity import JUDGE_MODEL, build_review_client
    p = argparse.ArgumentParser(description="Check series edges against his words")
    p.add_argument("--series-argument", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--review-model", default=JUDGE_MODEL,
                   help="Subscription reviewer for flagged edges (gemini-4-neon-high, claude-opus-5-5, or failover)")
    a = p.parse_args()
    load_dotenv(".env")
    series = json.loads(Path(a.series_argument).read_text())
    out = Path(a.out).resolve()
    items = rows(series)
    previous = {}
    if (out / "series-verify.json").exists():
        previous = {r["key"]: r for r in json.loads((out / "series-verify.json").read_text()).get("all", []) if "key" in r}
    reused = [x for x in items if x["key"] in previous]
    items_new = [x for x in items if x["key"] not in previous]
    gpt = CodexSubscriptionClient(model="gpt-6.1-sol", reasoning_effort="medium", max_output_tokens=16000)
    gpt.capture_usage_events = True
    g = gpt_check(items_new, out, Models(gpt, out / "gpt-check")) if items_new else []
    flagged = [x for x in items_new if any(r["edge_id"] == x["edge_id"] and (r["verdict"] != "holds" or not r["attribution_ok"])
                                           for r in g)]
    o = opus_check(flagged, out, build_review_client(a.review_model, claude_reasoning_effort="high")) if flagged else []
    # Unchanged edges replay their earlier GPT and final verdicts under their new edge ids.
    for x in reused:
        p = previous[x["key"]]
        g.append({"edge_id": x["edge_id"], **p["gpt"]})
        if p["judge"] == "claude":
            o.append({"edge_id": x["edge_id"], **p["final"]})
    result = report(items, g, o)
    result["reused_verdicts"] = len(reused)
    before = hashlib.sha256(Path(a.series_argument).read_bytes()).hexdigest()
    result["series_argument_sha256"] = before
    # Design section 4: an explicit edge his words do not connect becomes editorial; the edge stays.
    relabel = relabel_attribution(series, result)
    if relabel:
        Path(a.series_argument).write_text(json.dumps(series, ensure_ascii=False, indent=1))
        result["relabeled"] = relabel
        result["series_argument_sha256_after"] = hashlib.sha256(Path(a.series_argument).read_bytes()).hexdigest()
    result["fresh_nodes"] = [k for k, n in series["series_claims"].items() if not n["existing_claim"]]
    (out / "series-verify.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in result.items() if k != "all"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
