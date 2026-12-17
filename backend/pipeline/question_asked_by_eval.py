"""Eval harness for "who asked this question" (``asked_by``) on sermon question nodes.

Design: ``docs/wang-knowledge-platform/20-knowledge/question_asked_by_design_v1.md``.
Key: ``docs/wang-knowledge-platform/20-knowledge/fixtures/question_asked_by_eval_key_draft.json``
(draft until the owner signs it; a key written and graded by the same agent is not gold).

This module holds the deterministic parts only: the transcript speaker-label reader, the
label-based baseline, and the grader. It makes no model call.

Values of ``asked_by``:
- ``self``     the professor raised it himself (including rhetorical questions);
- ``audience`` someone in the room raised it (question, follow-up, interjection);
- ``quoted``   the professor relays a question someone outside the room has raised;
- ``unknown``  (predictions only) no evidence, so no verdict.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Optional

DEFAULT_KEY = (
    Path(__file__).resolve().parents[2]
    / "docs/wang-knowledge-platform/20-knowledge/fixtures/question_asked_by_eval_key_draft.json"
)
DEFAULT_DATA_BASE_DIR = Path("/opt/homebrew/var/www/church/web/data")

ASKED_BY = ("self", "audience", "quoted")

# Explicit speaker labels written into the transcripts by human editors, e.g.
# ``聽眾問: ...``  ``**教授：**...``  ``(聽眾插話: ...)``  ``（會眾提問：）...``  ``觀眾：「...」``  ``答：...``
_LABEL = re.compile(
    r"[\*（(\[]*\s*(?P<who>聽眾|听众|會眾|会众|觀眾|观众|學生|学生|教授|答)(?P<kind>[^\s:：\*（()）\]]{0,3})"
    r"\s*[\*）)\]]*\s*[:：]"
)
_PAREN_QUESTION = re.compile(r"[（(]\s*[問问]\s*[:：]")


def _role(who: str) -> str:
    return "self" if who in ("教授", "答") else "audience"


def labels_in(text: str) -> list[tuple[int, str]]:
    """Return ``[(start_offset, 'self'|'audience'), ...]`` for explicit speaker labels in one sentence."""
    found = [(m.start(), _role(m.group("who"))) for m in _LABEL.finditer(text or "")]
    found += [(m.start(), "audience") for m in _PAREN_QUESTION.finditer(text or "")]
    return sorted(found)


def label_speaker(sentences: list[dict[str, Any]], at: list[int], *, lookback: int = 3) -> tuple[str, str]:
    """Baseline verdict from explicit labels only. Returns ``(asked_by_or_unknown, evidence)``.

    The anchor sentence decides when it opens with a label. Otherwise the nearest earlier label within
    ``lookback`` sentences carries over. No label in reach means ``unknown``; absence of a label is
    not evidence that the professor asked.
    """
    idx = at[0] - 1
    anchor = labels_in(sentences[idx].get("text") or "")
    if anchor and anchor[0][0] <= 3:
        return anchor[0][1], f"label@{idx + 1}"
    for j in range(idx - 1, max(-1, idx - 1 - lookback), -1):
        prior = labels_in(sentences[j].get("text") or "")
        if prior:
            return prior[-1][1], f"label@{j + 1}"
    return "unknown", ""


def load_key(path: Path = DEFAULT_KEY) -> dict[str, Any]:
    key = json.loads(Path(path).read_text(encoding="utf-8"))
    ids = [item_id(i) for i in key["items"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate key ids")
    for i in key["items"]:
        if i["asked_by"] not in ASKED_BY or i["confidence"] not in ("high", "needs_owner"):
            raise ValueError(f"bad key item: {item_id(i)}")
    return key


def item_id(item: dict[str, Any]) -> str:
    return f"{item['series']}/{item['unit']}/{item['question_id']}"


def load_unit(data_base_dir: Path, series: str, unit: str) -> dict[str, Any]:
    p = Path(data_base_dir) / "unit_argument_series" / series / "units" / unit / "unit-argument.json"
    return json.loads(p.read_text(encoding="utf-8"))


def check_key_against_data(key: dict[str, Any], data_base_dir: Path = DEFAULT_DATA_BASE_DIR) -> list[str]:
    """List key items whose anchor sentence no longer matches the saved unit (key drift)."""
    drift = []
    for it in key["items"]:
        d = load_unit(data_base_dir, it["series"], it["unit"])
        n = d["nodes"].get(it["question_id"])
        if not n or n.get("kind") != "question":
            drift.append(item_id(it))
            continue
        a = d["sentences"][n["at"][0] - 1]
        if a["sentence_id"] != it["anchor_sentence_id"] or not a["text"].startswith(it["anchor_text"]):
            drift.append(item_id(it))
    return drift


def label_baseline(key: dict[str, Any], data_base_dir: Path = DEFAULT_DATA_BASE_DIR) -> dict[str, dict[str, str]]:
    """Run the label-only baseline over every key item."""
    preds: dict[str, dict[str, str]] = {}
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    for it in key["items"]:
        k = (it["series"], it["unit"])
        d = cache.setdefault(k, load_unit(data_base_dir, *k))
        n = d["nodes"][it["question_id"]]
        who, ev = label_speaker(d["sentences"], n["at"])
        preds[item_id(it)] = {"asked_by": who, "evidence": ev}
    return preds


def grade(predictions: dict[str, dict[str, str]], key: dict[str, Any]) -> dict[str, Any]:
    """Score predictions against the key. Only ``confidence == high`` items count toward the headline.

    Reported per round: correct, wrong (split by kind of error), unknown, missing, and the
    needs_owner items separately. ``audience_as_self`` is the error that must be zero: a person
    in the room asking must never be recorded as the professor asking.
    """
    by_basis: dict[str, Counter] = {}
    tot = Counter()
    wrong: list[dict[str, str]] = []
    owner_rows: list[dict[str, str]] = []
    for it in key["items"]:
        iid = item_id(it)
        got = (predictions.get(iid) or {}).get("asked_by", "missing")
        exp = it["asked_by"]
        if it["confidence"] != "high":
            owner_rows.append({"id": iid, "key_leaning": exp, "got": got, "note": it.get("note", "")})
            continue
        tot["scored"] += 1
        b = by_basis.setdefault(it["basis"], Counter())
        b["scored"] += 1
        if got == exp:
            tot["correct"] += 1
            b["correct"] += 1
        elif got in ("unknown", "missing"):
            tot[got] += 1
            b[got] += 1
        else:
            tot["wrong"] += 1
            b["wrong"] += 1
            tot[f"{exp}_as_{got}"] += 1
            wrong.append({"id": iid, "expected": exp, "got": got, "statement": it["statement"][:50]})
    return {
        "scored": tot["scored"],
        "correct": tot["correct"],
        "wrong": tot["wrong"],
        "unknown": tot["unknown"],
        "missing": tot["missing"],
        "audience_as_self": tot["audience_as_self"],
        "self_as_audience": tot["self_as_audience"],
        "other_wrong": tot["wrong"] - tot["audience_as_self"] - tot["self_as_audience"],
        "by_basis": {k: dict(v) for k, v in sorted(by_basis.items())},
        "wrong_items": wrong,
        "needs_owner": owner_rows,
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Grade asked_by predictions (label baseline by default)")
    ap.add_argument("--key", type=Path, default=DEFAULT_KEY)
    ap.add_argument("--data-base-dir", type=Path, default=DEFAULT_DATA_BASE_DIR)
    ap.add_argument("--predictions", type=Path, help="JSON {id: {asked_by}}; omit to run the label baseline")
    args = ap.parse_args(argv)
    key = load_key(args.key)
    drift = check_key_against_data(key, args.data_base_dir)
    preds = json.loads(args.predictions.read_text(encoding="utf-8")) if args.predictions else label_baseline(key, args.data_base_dir)
    print(json.dumps({"key_status": key["status"], "key_drift": drift, **grade(preds, key)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
