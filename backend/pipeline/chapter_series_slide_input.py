"""Compile one saved series argument unit into ordered slide-generation inputs."""

from __future__ import annotations

import hashlib
import json
import math
import re
from itertools import groupby
from pathlib import Path

from backend.pipeline.source_projection import project_script


def _compile_recording(rows, projection, source_id, passage, unit_id, title, source_sha, verses):
    pieces = []
    positions = {}
    previous = (0, 0)
    for paragraph, entries in groupby(rows, key=lambda item: item[1]["paragraph"]):
        match = re.fullmatch(r"S(\d{4,})", paragraph)
        index = int(match[1]) if match else 0
        if not 1 <= index <= len(projection.spoken_rows) or index <= previous[0]:
            raise ValueError(f"Unknown or unordered paragraph: {source_id}/{paragraph}")
        raw = projection.spoken_rows[index - 1]
        start, end = raw.get("start_time"), raw.get("end_time")
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)) or not 0 <= start < end:
            raise ValueError(f"Missing source timing: {source_id}/{paragraph}")
        text = raw["text"]
        sentences = []
        last_offset = 0
        for position, sentence in entries:
            left, right = sentence["start"], sentence["end"]
            if not last_offset <= left < right <= len(text) or text[left:right] != sentence["text"]:
                raise ValueError(f"Source sentence changed: {source_id}/{sentence['sentence_id']}")
            positions[position] = f"S{len(positions) + 1:04d}"
            sentences.append({
                "start": start + (end - start) * left / len(text),
                "end": start + (end - start) * right / len(text),
                "text": sentence["text"],
            })
            last_offset = right
        if sentences[0]["start"] < previous[1]:
            raise ValueError(f"Overlapping source times: {source_id}/{paragraph}")
        previous = index, sentences[-1]["end"]
        pieces.append({
            "id": f"U{len(pieces) + 1:03d}",
            "source_paragraph_key": paragraph,
            "start": sentences[0]["start"],
            "end": sentences[-1]["end"],
            "text": "".join(s["text"] for s in sentences),
            "sentences": sentences,
        })
    selection = {
        "schema_version": "chapter_exposition_decisions_v1",
        "passage": passage, "lecture": source_id, "source_id": source_id,
        "transcript_file": f"{source_id}.json", "transcript_sha256": source_sha,
        "subunit": {"id": unit_id, "title": title, "unit": verses[0]},
        "pieces": pieces, "claims_by_piece": {},
        "decisions": [{"id": p["id"], "keep": True, "verses": verses, "kind": "釋經"}
                      for p in pieces],
    }
    return selection, positions


def list_cases(argument: dict, positions: dict) -> list[dict]:
    """One slide per list he announces and then takes item by item (#921).

    The argument records each item as an example node illustrating the node that
    announces or sums up the list. Two or more such items make a list: from where he
    first points to an item to where he finishes the last, the items stay on one slide
    and appear in turn. Only sentences in this recording count."""
    sentences, nodes = argument["sentences"], argument["nodes"]
    items = {}
    for edge in argument["edges"]:
        item = nodes.get(edge["from_id"], {})
        if edge["relation"] == "illustrates" and item.get("kind") == "example":
            local = [i for i in edge["at"] if i in positions]
            starts = [i for i in item.get("at", []) if i in positions]
            if local and starts:
                items.setdefault(edge["to_id"], []).append((edge["from_id"], local, min(starts)))
    cases = []
    for target, runs in items.items():
        if len(runs) < 2:
            continue
        first = min(min(local) for _, local, _ in runs)
        last = max(max(local) for _, local, _ in runs)
        cases.append({
            "kind": "one_slide", "owner": "argument", "node": target,
            "from_text": sentences[first - 1]["text"], "to_text": sentences[last - 1]["text"],
            "why": f"他宣告的 {len(runs)} 項分項（{target}）留在同一張，隨原聲逐條顯示。",
        })
        # Each item shows when he starts it (U02: the centurion's point waited 47 s for
        # his comparison because the writer merged the two).
        for node, _, start in sorted(runs, key=lambda run: run[2]):
            cases.append({
                "kind": "item_start", "owner": "argument", "node": node,
                "source_text": sentences[start - 1]["text"],
                "why": f"分項 {node} 從這一句開始講，這一句要有一條要點交代它是甚麼；後面的說明另寫一條。",
            })
    return cases


def compile_unit(series_dir: Path, unit_id: str, passage: str, *, source_id: str | None = None) -> tuple[dict, dict]:
    """Return existing selection and outline inputs for one unit recording."""
    from backend.api.scripture import reference_slugs
    from backend.pipeline.chapter_slide_claims import OUTLINE_SCHEMA, claim_source_ranges

    if not re.fullmatch(r"U\d+", unit_id):
        raise ValueError(f"Invalid unit ID: {unit_id}")
    segmentation = json.loads((series_dir / "segmentation.json").read_bytes())
    unit = next((item for item in segmentation["units"] if item["unit_id"] == unit_id), None)
    if unit is None:
        raise ValueError(f"Unknown unit: {unit_id}")
    verses = reference_slugs(unit["passage"].split("；", 1)[0].replace("–", "-"))
    if not verses:
        raise ValueError(f"Unrecognized unit passage: {unit['passage']}")
    saved = (series_dir / "units" / unit_id / "unit-argument.json").read_bytes()
    argument = json.loads(saved)
    sources = {row["source_id"]: row for row in segmentation["sources"]}
    expected = {row["source_id"]: row for row in argument["sources"]}
    if source_id is None:
        if len(expected) != 1:
            raise ValueError(f"Select a recording for unit: {unit_id}")
        source_id = next(iter(expected))
    if source_id not in sources or source_id not in expected:
        raise ValueError(f"Unknown unit recording: {source_id}")
    descriptor = sources[source_id]
    raw = Path(descriptor["file"]).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != descriptor["sha256"] or sha != expected[source_id]["file_sha256"]:
        raise ValueError(f"Bound source changed: {source_id}")
    payload = json.loads(raw)
    if "script" in payload:
        projection = project_script(payload["script"])
    else:
        from backend.pipeline.argument_source import project_argument_source

        projection = project_argument_source(payload)
    if projection.body_sha256 != expected[source_id]["body_sha256"]:
        raise ValueError(f"Bound source body changed: {source_id}")
    sentences = argument["sentences"]
    spoken = [(i, row) for i, row in enumerate(sentences, 1)
              if row["source_id"] == source_id and row["modality"] == "spoken"]
    if not spoken:
        raise ValueError(f"No spoken material: {source_id}")
    selection, positions = _compile_recording(
        spoken, projection, source_id, passage, unit_id, unit["title"], sha, verses,
    )

    def anchors(at):
        if any(not 1 <= i <= len(sentences) for i in at):
            raise ValueError(f"Invalid argument sentence position: {unit_id}")
        return [{"fragment_id": sentences[i - 1]["sentence_id"], "quote": sentences[i - 1]["text"],
                 "sentences": [positions[i]]} for i in at if i in positions]

    claims = {}
    single_recording = len(expected) == 1
    for node_id, node in argument["nodes"].items():
        own = anchors(node["at"])
        claims[node_id] = {"claim_id": node_id, "group_id": unit_id, "kind": node["kind"],
                           "statement": node["statement"], "parent": None,
                           "stated": own[0]["sentences"][0] if own else "",
                           "own_passages": own, "evidence_steps": []}
    for i, edge in enumerate(argument["edges"], 1):
        origin, target = claims[edge["from_id"]], claims[edge["to_id"]]
        located = anchors(edge["at"])
        if single_recording or located:
            target["evidence_steps"].append({
                "evidence_step_id": f"edge-{i}", "step_type": edge["relation"],
                "source_node_id": origin["claim_id"], "statement": origin["statement"],
                "reason": edge["reason"], "anchors": located,
            })
    context = {
        "argument_cases": list_cases(argument, positions),
        "schema_version": OUTLINE_SCHEMA, "scope": "subunit", "passage": passage, "lecture": source_id,
        "decisions_sha256": hashlib.sha256(json.dumps(selection, ensure_ascii=False, indent=1).encode()).hexdigest(),
        "transcript_sha256": sha, "unit_argument_sha256": hashlib.sha256(saved).hexdigest(),
        "groups": [{"group_id": unit_id, "title": unit["title"]}],
        "claims": [claim for claim in claims.values()
                   if single_recording or claim["own_passages"] or claim["evidence_steps"]],
        "excluded": [],
    }
    context["claim_source_ranges"] = claim_source_ranges(context, selection)
    return selection, context
