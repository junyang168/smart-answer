"""Decide which native slides reach the argument layer (#889).

A slide goes to the Claim/Evidence models only when it holds something his words
do not: original PNG diagrams always go; a Markdown slide goes when Jev finds any
item missing from, or different from, what he says in the bound paragraph and the
paragraph before it. Colours are ignored (owner 2026-11-28: they are audience aids)
and the editors' pasted copies of slide text are removed from his words first, or
the slide would be compared with itself.

Jev only scores. The program applies the bar, and every verdict is saved next to
the frozen source snapshot so later steps read it instead of judging again.
Evidence: docs/wang-knowledge-platform/10-extraction/nysc2021_slide_screening_trial_20261129.md
"""
from __future__ import annotations

import difflib
import fcntl
import hashlib
import json
import re
from pathlib import Path

from backend.pipeline import argument_source

VERSION = "slide-screening.v1"
BAR = 0.5
QUESTIONS = {
    "missing": {"type": "noul",
        "instructions": ("slide_item 是講員投影片上的一項，his_words 是逐字稿裡他講解這張投影片的段落。"
                         "照 his_words 一步步讀：slide_item 裡的經節、詞語、文法、判斷和配對，逐字稿裡都有嗎？"
                         "措辭、次序、詳略不同都不算缺；標題或經文出處只要提到同一段經文就算有。"),
        "criteria": {"true": "slide_item 的每個內容逐字稿裡都有",
                     "false": "slide_item 至少有一個內容逐字稿裡沒有"}},
    "different": {"type": "noul",
        "instructions": ("slide_item 是講員投影片上的一項，his_words 是逐字稿裡他講解這張投影片的段落。"
                         "照 his_words 一步步讀，把 slide_item 的每個內容（經節、詞語、文法、判斷、配對、對每句的定性）"
                         "與逐字稿對同一內容的說法逐一對照。slide_item 和逐字稿說的一致嗎？措辭、次序、詳略不同不算不一致。"),
        "criteria": {"true": "凡逐字稿也說到的內容，slide_item 與它說的一致",
                     "false": "slide_item 至少有一處與逐字稿對同一內容的說法不同或相反"}},
}

_COLOUR = re.compile(r"【/?[^】]*】")
_NORM = re.compile(r"[\s*|\-—．。，,、:：;；「」『』（）().'\"‘’“”!！?？…~]+")
# A new item starts at a list marker or a scripture reference; anything else continues the line above.
_START = re.compile(r"^(\*|[A-Za-z][.'’‘′]|\d+[.、]\s|\d+\s+\D|[一二三四五六七八九十]+[、.]"
                    r"|(可|太|路|約|徒|羅|林|加|弗|腓|西|帖|提|多|來|雅|彼|猶|啟|創|出|但|賽|耶|結|詩|拉|尼)[前後上下]?\s*\d)")
_END = tuple("。．.！!？?」』")


def _norm(text: str) -> str:
    return _NORM.sub("", _COLOUR.sub("", text))


def items(markdown: str) -> list[str]:
    """Split one slide into items: table rows, list entries, references; wrapped lines are joined."""
    out: list[str | None] = []
    for raw in _COLOUR.sub("", markdown).replace("<br>", "\n").split("\n"):
        line = raw.strip().strip("　").strip()
        if not line or set(line) <= set("|-: "):
            if out and out[-1] is not None:
                out.append(None)
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|") if c.strip()]
            if cells:
                out.extend([" | ".join(cells), None])  # a table row never continues into the next line
            continue
        previous = out[-1] if out else None
        if previous is not None and not previous.endswith(_END) and not _START.match(line):
            out[-1] = previous + line
        else:
            out.append(line)
    return [i for i in out if i]


def spoken(text: str, slide_lines: set[str]) -> tuple[str, list[str]]:
    """His words without the editors' pasted slide lines (a line matching a slide line, or a short '*' bullet).

    A '**bold**' line is his own emphasised sentence, not a pasted bullet."""
    keep, removed = [], []
    for line in text.split("\n"):
        n = _norm(line)
        bullet = line.lstrip().startswith("*") and not line.lstrip().startswith("**")
        pasted = (bullet and len(n) <= 60) or (
            n and len(n) <= 120 and any(difflib.SequenceMatcher(None, n, s).ratio() >= 0.8 for s in slide_lines))
        (removed if pasted else keep).append(line)
    return "\n".join(keep), removed


def screening_path(source_path: Path) -> Path:
    return Path(source_path).with_suffix(".slide-screening.json")


def _file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _event_material(event: dict) -> str:
    return event.get("material_sha256") or event["payload_sha256"]


def screen(source_path, ports) -> dict:
    """Score every native slide of one frozen source snapshot once; reuse the saved verdicts."""
    from backend.pipeline.claim_flash_common import jev

    source_path = Path(source_path).resolve()
    out = screening_path(source_path)
    with out.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if out.exists():
            saved = json.loads(out.read_bytes())
            _check(saved, source_path)
            return saved
        package = json.loads(source_path.read_bytes())
        events = package.get("native_slides", {}).get("events", [])
        rows = argument_source.project_argument_source(package).body_rows
        order = [str(r["index"]) for r in rows]
        text = {str(r["index"]): r["text"] for r in rows}
        lines = {_norm(i) for e in events if e.get("markdown") for i in items(e["markdown"])} - {""}
        calls = out.with_suffix("")  # <snapshot>.slide-screening/ holds the Jev call records
        verdicts = []
        for event in events:
            pid = str(event["paragraph_bindings"][0]["paragraph_id"])
            entry = dict(event_id=event["event_id"], material_sha256=_event_material(event),
                         input_form=event["input_form"], paragraph_id=pid)
            if event["input_form"] != "reviewed_markdown":
                verdicts.append(dict(entry, decision="keep", reason="diagram"))
                continue
            at = order.index(pid)
            reference_ids = order[max(0, at - 1): at + 1]
            parts = [spoken(text[r], lines) for r in reference_ids]
            words = "\n\n".join(p[0] for p in parts)
            scored = []
            for item in items(event["markdown"]):
                answer = jev(calls, ports, {"slide_item": item, "his_words": words}, QUESTIONS)
                scored.append(dict(text=item, present=answer["missing"], consistent=answer["different"]))
            low = [s for s in scored if s["present"] < BAR or s["consistent"] < BAR]
            verdicts.append(dict(entry, reference_paragraph_ids=reference_ids,
                                 removed_pasted_lines=[l for p in parts for l in p[1]], items=scored,
                                 decision="keep" if low else "leave_out",
                                 reason="adds_or_differs" if low else "covered_by_his_words"))
        record = dict(version=VERSION, source_sha256=_file_sha(source_path), bar=BAR,
                      questions_sha256=hashlib.sha256(json.dumps(QUESTIONS, ensure_ascii=False,
                                                                 sort_keys=True).encode()).hexdigest(),
                      events=verdicts)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(out)
        return record


def _check(record: dict, source_path: Path) -> None:
    if record.get("version") != VERSION or record.get("source_sha256") != _file_sha(source_path):
        raise ValueError(f"slide screening does not belong to this source snapshot: {source_path}")


def admitted_events(source: dict, source_path) -> list[dict]:
    """The native slide events the argument layer may read. Fails closed without a matching screening."""
    events = source.get("native_slides", {}).get("events", [])
    if not events:
        return []
    path = screening_path(Path(source_path).resolve())
    if not path.exists():
        raise ValueError(f"native slides have no screening record; run slide_screening.screen: {path}")
    record = json.loads(path.read_bytes())
    _check(record, Path(source_path).resolve())
    verdicts = {v["event_id"]: v for v in record["events"]}
    if set(verdicts) != {e["event_id"] for e in events}:
        raise ValueError("slide screening covers different events than the source")
    kept = []
    for event in events:
        verdict = verdicts[event["event_id"]]
        if verdict["material_sha256"] != _event_material(event):
            raise ValueError(f"slide material changed after screening: {event['event_id']}")
        if verdict["decision"] == "keep":
            kept.append(event)
    return kept
