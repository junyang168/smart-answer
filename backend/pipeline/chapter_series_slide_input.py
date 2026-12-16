"""Compile one saved series argument unit into ordered slide-generation inputs."""

from __future__ import annotations

import hashlib
import json
import math
import re
from itertools import groupby
from pathlib import Path

from backend.pipeline.source_projection import project_script


def _cjk_bigrams(text: str) -> set[str]:
    chars = [c for c in text if "\u4e00" <= c <= "\u9fff"]
    return {chars[i] + chars[i + 1] for i in range(len(chars) - 1)}


def _is_out_of_order_duplicate(
    start: float,
    end: float,
    text: str,
    prev_end: float,
    later_rows: list[dict],
) -> bool:
    """Detect a legacy duplicate paragraph whose force-aligned audio jumped past the next paragraph
    and duplicates a later canonical paragraph covering the same audio span and text."""
    if not later_rows or end <= start:
        return False
    nxt = later_rows[0]
    nxt_start, nxt_end = nxt.get("start_time"), nxt.get("end_time")
    if not (
        isinstance(nxt_start, (int, float))
        and isinstance(nxt_end, (int, float))
        and prev_end <= nxt_start < nxt_end <= start
    ):
        return False
    dur = end - start
    own_bg = _cjk_bigrams(text)
    if not own_bg:
        return False
    for cand in later_rows[1:]:
        cs, ce = cand.get("start_time"), cand.get("end_time")
        if not (isinstance(cs, (int, float)) and isinstance(ce, (int, float)) and cs < ce):
            continue
        overlap = max(0.0, min(end, ce) - max(start, cs))
        if overlap / dur < 0.8:
            continue
        cand_bg = _cjk_bigrams(cand.get("text") or "")
        if cand_bg and len(own_bg & cand_bg) / len(own_bg) >= 0.5:
            return True
    return False


def _compile_recording(rows, projection, source_id, passage, unit_id, title, source_sha, verses, corrections=None):
    pieces = []
    positions = {}
    previous = (0, 0)
    spoken_rows = projection.spoken_rows
    if any(not r.get("text") for r in spoken_rows):
        non_empty = [r for r in spoken_rows if r.get("text")]
        if non_empty:
            spoken_rows = non_empty
    grouped = [(paragraph, list(entries)) for paragraph, entries in groupby(rows, key=lambda item: item[1]["paragraph"])]
    for group_idx, (paragraph, entries) in enumerate(grouped):
        match = re.fullmatch(r"S(\d{4,})", paragraph)
        index = int(match[1]) if match else 0
        if not 1 <= index <= len(spoken_rows) or index <= previous[0]:
            raise ValueError(f"Unknown or unordered paragraph: {source_id}/{paragraph}")
        raw = spoken_rows[index - 1]
        start, end = raw.get("start_time"), raw.get("end_time")
        if (fix := (corrections or {}).get(paragraph)):
            if fix["was_end_time"] != end:
                raise ValueError(f"Time correction does not match the source: {source_id}/{paragraph}")
            end = fix["end_time"]
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)) or not 0 <= start < end:
            raise ValueError(f"Missing source timing: {source_id}/{paragraph}")
        later_raws = []
        for next_para, _ in grouped[group_idx + 1:]:
            nm = re.fullmatch(r"S(\d{4,})", next_para)
            nidx = int(nm[1]) if nm else 0
            if 1 <= nidx <= len(spoken_rows):
                later_raws.append(spoken_rows[nidx - 1])
        if _is_out_of_order_duplicate(start, end, raw["text"], previous[1], later_raws):
            previous = index, previous[1]
            continue
        if start < previous[1]:
            if previous[1] - start <= 60.0 and end > previous[1]:
                start = previous[1]
            elif (
                previous[1] - start <= 60.0
                and end <= previous[1]
                and any(
                    max(0.0, min(end, p["end"]) - max(start, p["start"])) / (end - start) >= 0.75
                    for p in pieces[-5:]
                )
            ):
                # Backward-contained ASR duplicate whose audio span was already emitted within 60s
                # (e.g. 專題講論：比喻 L3 S0027 1200-1207s inside S0025 1201-1209s).
                previous = index, previous[1]
                continue
            else:
                raise ValueError(f"Overlapping source times: {source_id}/{paragraph}")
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


def unit_chapters(passage: str, first_segment_verses: list[str], *, default_passage: str = "") -> list[int]:
    """Chapters of the unit's own book named in its passage (「太13:53–58；太14；太15:21–28；可1」
    → 13, 14, 15, and cross-chapter ranges like 「以弗所書5:18–6:9」 → 5, 6). Other books are
    labelled through scriptures, not the slide's verse field."""
    from backend.api.scripture import reference_slugs

    default_parts = default_passage.split("-") if default_passage else []
    book = default_parts[0] if len(default_parts) >= 2 and default_parts[1].isdigit() else first_segment_verses[0].split("-")[0]
    normalized = re.sub(r"[–—−~～]", "-", passage)
    parts = re.split(r"[；;]", normalized)
    name = re.match(r"\D+", parts[0].strip())
    chapters: set[int] = set()
    if len(default_parts) >= 2 and default_parts[1].isdigit():
        chapters.add(int(default_parts[1]))
    for part in parts:
        stripped = part.strip()
        slugs = reference_slugs(stripped) or []
        part_belongs_to_book = False
        for slug in slugs:
            if slug.split("-")[0] == book:
                chapters.add(int(slug.split("-")[1]))
                part_belongs_to_book = True
        # Cross-chapter range of the same book (e.g. 「以弗所書5:18-6:9」 or 「太5-7」):
        # reference_slugs() only returns the start chapter, so expand the chapter span explicitly.
        if part_belongs_to_book:
            for m in re.finditer(r"(\d+)\s*:\s*\d+\s*-\s*(\d+)\s*:\s*\d+", stripped):
                c1, c2 = int(m[1]), int(m[2])
                if c1 < c2 and c2 - c1 <= 20:
                    chapters.update(range(c1, c2 + 1))
        # A bare chapter or bare chapter range of the same book (「太14」 or 「太13-15」).
        if name:
            if (bare := re.fullmatch(rf"{re.escape(name.group())}\s*(\d+)", stripped)):
                chapters.add(int(bare[1]))
            elif (bare_rng := re.fullmatch(rf"{re.escape(name.group())}\s*(\d+)\s*-\s*(\d+)", stripped)):
                c1, c2 = int(bare_rng[1]), int(bare_rng[2])
                if c1 < c2 and c2 - c1 <= 20:
                    chapters.update(range(c1, c2 + 1))
    return sorted(chapters)


def time_corrections(series_dir: Path, source_id: str) -> dict:
    """Owner-ruled paragraph end times, kept beside the series and never written into the source.

    `time-corrections.json`: {"corrections": [{"source_id", "paragraph", "was_end_time", "end_time",
    "ruling"}]}. A correction applies only while the source still has `was_end_time`, and may only
    move an end earlier, to or after the paragraph's own start."""
    path = series_dir / "time-corrections.json"
    if not path.is_file():
        return {}
    found = {}
    for row in json.loads(path.read_text())["corrections"]:
        if row["source_id"] != source_id:
            continue
        if not isinstance(row.get("ruling"), str) or not row["ruling"].strip() or row["end_time"] >= row["was_end_time"]:
            raise ValueError(f"Invalid time correction: {source_id}/{row.get('paragraph')}")
        found[row["paragraph"]] = row
    return found


def list_cases(
    argument: dict,
    positions: dict,
    *,
    sentence_times: dict[str, tuple[float, float]] | None = None,
) -> list[dict]:
    """Slide structure from the argument tree, not from rules for particular shapes.

    A node's children are the nodes linked to it (its reasons, examples, background,
    answers). Owner 2026-12-01: 「一個論點連同它直接的理由、例子、背景放一張；底下還有
    內容的各自另起一張」. So:
    - two or more children with nothing under them stay on one slide (U02: three healings);
    - children with their own sub-argument are left to the writer to put on their own
      slides (U03: three reactions, each with its story and explanation);
    - wherever two or more branches leave a node, each branch's first sentence changes the
      screen (U02: the centurion at S0008; U03: the storm at 13:43, Gadara at 14:54).
    Only sentences in this recording count."""
    sentences, nodes = argument["sentences"], argument["nodes"]
    children: dict[str, list] = {}
    for edge in argument["edges"]:
        if edge["from_id"] != edge["to_id"] and edge["from_id"] in nodes and edge["to_id"] in nodes:
            children.setdefault(edge["to_id"], []).append(edge)

    def local(values):
        return [i for i in values if i in positions]

    def start(node, seen=None):
        seen = seen if seen is not None else set()
        if node in seen:
            return None
        seen.add(node)
        found = local(nodes[node].get("at", []))
        for edge in children.get(node, []):
            if (sub := start(edge["from_id"], seen)) is not None:
                found.append(sub)
        return min(found) if found else None

    cases, starts = [], set()
    for parent, edges in children.items():
        kids = {}
        for edge in edges:
            if (begin := start(edge["from_id"])) is not None:
                kids.setdefault(edge["from_id"], (begin, local(edge["at"]) or [begin]))
        if len(kids) < 2:
            continue
        leaves = {kid: span for kid, span in kids.items() if kid not in children}
        # Only parallel examples (U02's three healings) are a list he walks through item by
        # item and are shown without a point limit; a claim's reasons and background are not
        # (U05: question, two reasons and an example let ten points through).
        examples = {edge["from_id"] for edge in edges if edge["relation"] == "illustrates"}
        if len(leaves) >= 2:
            first = min(min(span) for _, span in leaves.values())
            last = max(max(span) for _, span in leaves.values())
            s0 = sentences[first - 1]
            s1 = sentences[last - 1]
            if sentence_times is not None and positions[first] in sentence_times and positions[last] in sentence_times:
                t0 = sentence_times[positions[first]][0]
                t1 = sentence_times[positions[last]][1]
            else:
                t0 = s0.get("start")
                t1 = s1.get("end")
            listed = len(set(leaves) & examples) >= 2
            different_source = bool(
                s0.get("source_id") and s1.get("source_id") and s0.get("source_id") != s1.get("source_id")
            )
            # Never force a one_slide constraint across two recordings (timestamps reset per recording),
            # across >50 sentences (e.g. Dallas 4 U14 C007 had 2 illustrates leaves at S0009 and S0072),
            # or across a span crowded with >6 distinct nodes when not a parallel example list (e.g.
            # 2 Cor (4) U14 C005 spanned S0029..S0078 with 16 intervening nodes, making one_slide +
            # 6-point cap mathematically unsatisfiable).
            intervening_nodes = [
                nid for nid in nodes
                if nid != parent and nid not in leaves
                and (ns := start(nid)) is not None and first <= ns <= last
            ]
            too_long = (
                different_source
                or (isinstance(t0, (int, float)) and isinstance(t1, (int, float)) and (t1 < t0 or t1 - t0 > 300.0))
                or (last - first > 50)
                or (not listed and len(leaves) + len(intervening_nodes) > 6)
            )
            if not too_long and (listed or len(leaves) <= 6):
                cases.append({
                    "kind": "one_slide", "owner": "argument", "node": parent,
                    "from": positions[first], "to": positions[last],
                    "from_text": sentences[first - 1]["text"], "to_text": sentences[last - 1]["text"],
                    **({"listed": True} if listed else {}),
                    "why": f"{parent} 底下的 {len(leaves)} 項各自沒有下層論證，留在同一張，隨原聲逐條顯示。",
                })
        # The screen must change where each of several parallel examples starts (U02's
        # healings, U03's reactions). A question's two routes to its answer, or a story
        # that builds up to a point (U06's chocolate), may be listened to first.
        if len(examples) < 2:
            continue
        for kid, (begin, _) in sorted(kids.items(), key=lambda item: item[1][0]):
            if begin in starts or kid not in examples:
                continue
            starts.add(begin)
            cases.append({
                "kind": "branch_start", "owner": "argument", "node": kid,
                "at": positions[begin],
                "source_text": sentences[begin - 1]["text"],
                "why": f"{parent} 的一支論證（{kid}）從這一句開始，畫面要在這時換張或出現新的要點。",
            })
    return cases


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_int(token: str) -> int:
    if token == "十":
        return 10
    if "十" in token:
        left, right = token.split("十", 1)
        tens = _CN_DIGITS[left] if left else 1
        ones = _CN_DIGITS[right] if right else 0
        return tens * 10 + ones
    val = 0
    for ch in token:
        val = val * 10 + _CN_DIGITS[ch]
    return val


def _normalize_passage_numerals(text: str) -> str:
    """Convert Chinese chapter numerals like '太十六1–4' -> '太16:1-4' for reference_slugs."""
    text = text.replace("–", "-").replace("—", "-")
    text = re.sub(
        r"([零〇一二三四五六七八九十]+)\s*章?\s*(\d+)",
        lambda m: f"{_cn_int(m.group(1))}:{m.group(2)}",
        text,
    )
    return re.sub(
        r"([零〇一二三四五六七八九十]+)章",
        lambda m: str(_cn_int(m.group(1))),
        text,
    )


def _load_source_projection(descriptor: dict, expected_entry: dict, source_id: str):
    """Load and verify a bound source recording, with SHA-addressed & published fallbacks."""
    source_path = Path(descriptor["file"])
    expected_sha = expected_entry["file_sha256"]
    if expected_sha != descriptor["sha256"] and source_path.parent.is_dir():
        # Stage 1 targeted repair may bind a refreshed immutable snapshot in the same sources/ dir.
        alt = next(source_path.parent.glob(f"*-{expected_sha}.json"), None)
        if alt is not None and alt.is_file():
            source_path = alt
    used_published_fallback = False
    if source_path.is_file():
        raw = source_path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if sha != expected_sha or (source_path == Path(descriptor["file"]) and sha != descriptor["sha256"]):
            raise ValueError(f"Bound source changed: {source_id}")
    else:
        from backend.api.config import DATA_BASE_PATH

        fallback = Path(DATA_BASE_PATH) / "script_published" / f"{source_id}.json"
        if not fallback.is_file():
            raise FileNotFoundError(f"Bound source file missing: {source_path}")
        raw = fallback.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        used_published_fallback = True
    payload = json.loads(raw)
    if "script" in payload:
        projection = project_script(payload["script"])
    else:
        from backend.pipeline.argument_source import project_argument_source

        projection = project_argument_source(payload)
    # When falling back from a deleted argument-source-package.v1 (which hashed spoken+slide rows)
    # to script_published (spoken-only), _compile_recording still strictly verifies every spoken
    # paragraph index and exact character slice against argument["sentences"].
    if not (used_published_fallback and expected_entry.get("source_schema") == "argument-source-package.v1"):
        if projection.body_sha256 != expected_entry["body_sha256"]:
            raise ValueError(f"Bound source body changed: {source_id}")
    return projection, sha


def compile_unit(series_dir: Path, unit_id: str, passage: str, *,
                 source_id: str | None = None, unit_mode: bool = False) -> tuple[dict, dict]:
    """Return existing selection and outline inputs for one unit recording, or the full multi-recording unit when unit_mode=True."""
    from backend.api.scripture import reference_slugs
    from backend.pipeline.chapter_slide_claims import OUTLINE_SCHEMA, claim_source_ranges

    if not re.fullmatch(r"U\d+", unit_id):
        raise ValueError(f"Invalid unit ID: {unit_id}")
    segmentation = json.loads((series_dir / "segmentation.json").read_bytes())
    unit = next((item for item in segmentation["units"] if item["unit_id"] == unit_id), None)
    if unit is None:
        raise ValueError(f"Unknown unit: {unit_id}")
    normalized_first = _normalize_passage_numerals(unit["passage"].split("；", 1)[0])
    verses = reference_slugs(normalized_first)
    if not verses:
        if passage and re.fullmatch(r"[a-z0-9]+-\d+-\d+-\d+", passage):
            verses = [passage]
        else:
            raise ValueError(f"Unrecognized unit passage: {unit['passage']}")
    saved = (series_dir / "units" / unit_id / "unit-argument.json").read_bytes()
    argument = json.loads(saved)
    sources = {row["source_id"]: row for row in segmentation["sources"]}
    expected = {row["source_id"]: row for row in argument["sources"]}
    multi_unit = unit_mode and source_id is None and len(expected) > 1
    if not multi_unit:
        if source_id is None:
            if len(expected) != 1:
                raise ValueError(f"Select a recording for unit: {unit_id}")
            source_id = next(iter(expected))
        if source_id not in sources or source_id not in expected:
            raise ValueError(f"Unknown unit recording: {source_id}")

    sentences = argument["sentences"]
    recording_boundaries: list[str] = []
    if multi_unit:
        ordered_sids = [row["source_id"] for row in segmentation["sources"] if row["source_id"] in expected]
        if len(ordered_sids) != len(expected):
            raise ValueError(f"Missing source descriptors for unit: {unit_id}")
        all_pieces: list[dict] = []
        all_decisions: list[dict] = []
        positions: dict[int, str] = {}
        source_meta: list[dict] = []
        sha_parts: list[str] = []
        for idx_rec, sid in enumerate(ordered_sids):
            projection, rec_sha = _load_source_projection(sources[sid], expected[sid], sid)
            sha_parts.append(f"{sid}:{rec_sha}")
            spoken = [(i, row) for i, row in enumerate(sentences, 1)
                      if row["source_id"] == sid and row["modality"] == "spoken"]
            if not spoken:
                raise ValueError(f"No spoken material: {sid}")
            rec_sel, rec_pos = _compile_recording(
                spoken, projection, sid, passage, unit_id, unit["title"], rec_sha, verses,
                corrections=time_corrections(series_dir, sid),
            )
            sent_offset = len(positions)
            first_global = f"S{sent_offset + 1:04d}"
            if idx_rec > 0:
                recording_boundaries.append(first_global)
            for orig_pos, local_sid in rec_pos.items():
                local_num = int(local_sid[1:])
                positions[orig_pos] = f"S{sent_offset + local_num:04d}"
            last_global = f"S{len(positions):04d}"
            source_meta.append({
                "source_id": sid,
                "transcript_file": f"{sid}.json",
                "transcript_sha256": rec_sha,
                "first_sentence": first_global,
                "last_sentence": last_global,
            })
            for piece in rec_sel["pieces"]:
                new_id = f"U{len(all_pieces) + 1:03d}"
                all_pieces.append({
                    **piece,
                    "id": new_id,
                    "source_id": sid,
                    "transcript_file": f"{sid}.json",
                    "transcript_sha256": rec_sha,
                })
                all_decisions.append({"id": new_id, "keep": True, "verses": verses, "kind": "釋經"})
        sha = hashlib.sha256("\n".join(sha_parts).encode()).hexdigest()
        lecture_label = unit_id
        selection = {
            "schema_version": "chapter_exposition_decisions_v1",
            "unit_mode": True,
            "passage": passage, "lecture": lecture_label, "source_id": lecture_label,
            "transcript_file": f"{unit_id}.unit.json", "transcript_sha256": sha,
            "sources": source_meta,
            "subunit": {"id": unit_id, "title": unit["title"], "unit": verses[0]},
            "pieces": all_pieces, "claims_by_piece": {},
            "decisions": all_decisions,
        }
        full_unit_scope = True
    else:
        assert source_id is not None
        projection, sha = _load_source_projection(sources[source_id], expected[source_id], source_id)
        spoken = [(i, row) for i, row in enumerate(sentences, 1)
                  if row["source_id"] == source_id and row["modality"] == "spoken"]
        if not spoken:
            raise ValueError(f"No spoken material: {source_id}")
        selection, positions = _compile_recording(
            spoken, projection, source_id, passage, unit_id, unit["title"], sha, verses,
            corrections=time_corrections(series_dir, source_id),
        )
        lecture_label = source_id
        full_unit_scope = len(expected) == 1

    def anchors(at):
        if any(not 1 <= i <= len(sentences) for i in at):
            raise ValueError(f"Invalid argument sentence position: {unit_id}")
        return [{"fragment_id": sentences[i - 1]["sentence_id"], "quote": sentences[i - 1]["text"],
                 "sentences": [positions[i]]} for i in at if i in positions]

    claims = {}
    for node_id, node in argument["nodes"].items():
        own = anchors(node["at"])
        claims[node_id] = {"claim_id": node_id, "group_id": unit_id, "kind": node["kind"],
                           "statement": node["statement"], "parent": None,
                           "stated": own[0]["sentences"][0] if own else "",
                           "own_passages": own, "evidence_steps": []}
    for i, edge in enumerate(argument["edges"], 1):
        origin, target = claims[edge["from_id"]], claims[edge["to_id"]]
        located = anchors(edge["at"])
        if full_unit_scope or located:
            target["evidence_steps"].append({
                "evidence_step_id": f"edge-{i}", "step_type": edge["relation"],
                "source_node_id": origin["claim_id"], "statement": origin["statement"],
                "reason": edge["reason"], "anchors": located,
            })
    valid_sids = set(positions.values())
    prof_slides_path = series_dir / "units" / unit_id / "professor-slides.json"
    prof_slides_sha = None
    prof_diagram_spans: list[dict] = []
    prof_notes: list[dict] = []
    if prof_slides_path.is_file():
        prof_raw = prof_slides_path.read_bytes()
        prof_slides_sha = hashlib.sha256(prof_raw).hexdigest()
        prof_doc = json.loads(prof_raw)
        if prof_doc.get("schema_version") != "professor-slides.v1":
            raise ValueError(f"Unsupported professor-slides schema: {prof_slides_path}")
        if prof_doc.get("unit_id") != unit_id:
            raise ValueError(f"professor-slides unit_id mismatch: {prof_slides_path}")
        fallback_claim = next(iter(claims.values()), None)
        for diag in prof_doc.get("diagrams") or []:
            if not multi_unit and diag.get("source_id") and diag["source_id"] != source_id:
                continue
            if diag.get("media_type") != "image/png" or not diag.get("image_url") or not diag.get("sha256"):
                raise ValueError(f"Invalid PNG diagram in {prof_slides_path}: {diag.get('title')}")
            entry = {
                k: diag[k]
                for k in ("sha256", "title", "origin", "kind", "media_type", "image_url", "width", "height", "alt", "labels")
                if k in diag
            }
            if diag.get("claim_id") and diag["claim_id"] in claims:
                target_claims = [claims[diag["claim_id"]]]
            elif diag.get("first") and diag.get("last"):
                lo, hi = diag["first"], diag["last"]
                target_claims = [
                    c for c in claims.values()
                    if (c.get("stated") and lo <= c["stated"] <= hi)
                    or any(lo <= s <= hi for p in c.get("own_passages", []) for s in p.get("sentences", []))
                    or any(lo <= s <= hi for st in c.get("evidence_steps", []) for a in st.get("anchors", []) for s in a.get("sentences", []))
                ] or ([fallback_claim] if fallback_claim is not None else [])
            else:
                target_claims = [fallback_claim] if fallback_claim is not None else []
            for target_claim in target_claims:
                target_claim.setdefault("diagrams", []).append(entry)
            if diag.get("first") and diag.get("last"):
                if diag["first"] not in valid_sids or diag["last"] not in valid_sids or diag["first"] > diag["last"]:
                    raise ValueError(f"Invalid diagram span in {prof_slides_path}: {diag['first']}..{diag['last']}")
                prof_diagram_spans.append({
                    "sha256": diag["sha256"],
                    "first": diag["first"],
                    "last": diag["last"],
                })
        for note in prof_doc.get("professor_slide_notes") or []:
            if not multi_unit and note.get("source_id") and note["source_id"] != source_id:
                continue
            prof_notes.append(note)

    sentence_times: dict[str, tuple[float, float]] = {}
    sid_counter = 0
    for piece in selection.get("pieces") or []:
        for sent in piece.get("sentences") or []:
            sid_counter += 1
            st, en = sent.get("start"), sent.get("end")
            if isinstance(st, (int, float)) and isinstance(en, (int, float)):
                sentence_times[f"S{sid_counter:04d}"] = (float(st), float(en))

    context = {
        "argument_cases": list_cases(argument, positions, sentence_times=sentence_times),
        **({"unit_chapters": chapters} if len(chapters := unit_chapters(unit["passage"], verses, default_passage=passage)) > 1 else {}),
        # A unit that spans several recordings is cut at each recording's edge: a node whose text
        # sits in another lecture is not in this lecture's claims. Keep the whole unit's links
        # (node IDs only) so a question can still reach the points that answer it (U15).
        # Lists, not tuples: the saved context is compared with a fresh compile after a JSON round trip.
        **({} if full_unit_scope else {"argument_links": [list(pair) for pair in sorted(
            {tuple(sorted((e["from_id"], e["to_id"]))) for e in argument["edges"]})]}),
        **({"unit_mode": True, "recording_boundaries": recording_boundaries} if multi_unit else {}),
        **({"diagram_spans": prof_diagram_spans} if prof_diagram_spans else {}),
        **({"professor_slide_notes": prof_notes} if prof_notes else {}),
        **({"professor_slides_sha256": prof_slides_sha} if prof_slides_sha else {}),
        "schema_version": OUTLINE_SCHEMA, "scope": "subunit", "passage": passage, "lecture": lecture_label,
        "decisions_sha256": hashlib.sha256(json.dumps(selection, ensure_ascii=False, indent=1).encode()).hexdigest(),
        "transcript_sha256": sha, "unit_argument_sha256": hashlib.sha256(saved).hexdigest(),
        "groups": [{"group_id": unit_id, "title": unit["title"]}],
        "claims": [claim for claim in claims.values()
                   if full_unit_scope or claim["own_passages"] or claim["evidence_steps"]],
        "excluded": [],
    }
    context["claim_source_ranges"] = claim_source_ranges(context, selection)
    return selection, context
