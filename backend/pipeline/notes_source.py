"""Deterministic parser and SHA-bound source projector for exegesis notes manuscripts (#999).

Reads ``notes_to_surmon/<project_id>/final.md`` + ``meta.json`` while enforcing strict source
isolation (rejecting ``project_type == "transcript"`` editorial views, ``馬太福音查經`` series
projects, and symlinks pointing into ``transcripts_to_manuscript/``).

Preserves Markdown heading trees as ``heading_path`` + ``section_category`` metadata without
emitting headings as standalone blocks (preventing duplicate claims from headings), keeps fenced
structure/chiasm outlines (``outline_block``) and Markdown tables (``table``) atomic, and builds
SHA-bound ``notes_source_v1`` packages compatible with downstream argument extraction, Fidelity,
and Round-trip verification.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "notes_source_v1"
SOURCE_TYPE = "notes_manuscript"
MATTHEW_NOTES_SERIES_ID = "d5c55bdf-6375-49e9-a08d-22eda1eaf21d"
MATTHEW_STUDY_TRANSCRIPT_SERIES_ID = "0baa704e-dcc6-4b7d-a004-8332e274701e"
EXCLUDED_TRANSCRIPT_SERIES_IDS = frozenset({MATTHEW_STUDY_TRANSCRIPT_SERIES_ID})
CONTENT_CATEGORIES = ("釋經", "神學意義", "生活應用", "附錄")

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_FENCE_RE = re.compile(r"^```")
_HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+")
_BOLD_SUBHEADING_RE = re.compile(r"^\*\*([^*]+?)\*\*\s*$")
_IMAGE_RE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$")
_PAGE_COMMENT_RE = re.compile(r"^<!--\s*Page:\s*(.+?)\s*-->$")
_GREEK_HEBREW_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff\u0590-\u05ff]")
_SENTENCE_RE = re.compile(r"[^。？！?!\n]+[。？！?!」』）)]*|[。？！?!」』）)]+")


def category_of(heading: str) -> str | None:
    """Normalize category headings like ``釋經（Exegesis）`` -> ``釋經``."""
    name = re.sub(r"[（(].*$", "", heading).strip()
    return name if name in CONTENT_CATEGORIES else None


def _is_standalone_bold_subheading(stripped: str) -> str | None:
    m = _BOLD_SUBHEADING_RE.match(stripped)
    if not m:
        return None
    inner = m.group(1).strip()
    if not inner or len(inner) > 45 or inner.endswith(("。", "？", "！", "?", "!")):
        return None
    return inner


def _extract_inline_notes(text: str) -> list[dict[str, str]]:
    """Detect parenthetical Greek/Hebrew exegetical glosses without altering verbatim text."""
    notes: list[dict[str, str]] = []
    for m in re.finditer(r"[（(]([^()（）]{2,120})[）)]", text):
        inner = m.group(1).strip()
        if _GREEK_HEBREW_RE.search(inner):
            notes.append({"kind": "parenthetical_original", "text": inner})
    return notes


def _split_prose_sentences(text: str) -> list[tuple[str, int, int]]:
    """Split prose text into non-overlapping sentences with exact character offsets."""
    spans: list[tuple[str, int, int]] = []
    for m in _SENTENCE_RE.finditer(text):
        piece = m.group(0)
        if not piece.strip():
            continue
        spans.append((piece, m.start(), m.end()))
    if not spans and text.strip():
        spans.append((text, 0, len(text)))
    return spans


def parse_notes_markdown(markdown_text: str) -> dict[str, Any]:
    """Parse ``final.md`` into heading-anchored blocks and top-level ``##`` sections."""
    lines = markdown_text.splitlines()
    blocks: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []

    doc_title = ""
    doc_subtitle = ""

    # heading_stack stores tuples of (level, text); bold subheadings use synthetic level 5
    heading_stack: list[tuple[int, str]] = []
    cur_category = "釋經"
    cur_section: dict[str, Any] | None = None

    def _current_heading_path() -> list[str]:
        return [text for _, text in heading_stack]

    def _push_heading(level: int, text: str) -> None:
        nonlocal doc_title, cur_category, cur_section
        while heading_stack and heading_stack[-1][0] >= level:
            heading_stack.pop()
        heading_stack.append((level, text))
        if level == 1 and not doc_title:
            doc_title = text
        elif level == 2:
            cur_category = "釋經"
            sec_id = f"S{len(sections) + 1:02d}"
            cur_section = {
                "section_id": sec_id,
                "title": text,
                "first_block": None,
                "last_block": None,
                "block_indices": [],
                "categories": [],
                "char_count": 0,
                "line_start": i + 1,
                "line_end": i + 1,
            }
            sections.append(cur_section)
        elif level == 3:
            cat = category_of(text)
            if cat:
                cur_category = cat

    def _add_block(
        block_kind: str,
        raw_text: str,
        line_start: int,
        line_end: int,
        extra: dict[str, Any] | None = None,
    ) -> None:
        text = raw_text.strip("\n")
        if block_kind != "outline_block":
            text = text.strip()
        if not text.strip():
            return

        bid = f"B{len(blocks) + 1:03d}"
        idx = len(blocks)
        sec_id = cur_section["section_id"] if cur_section is not None else "S00"
        inline_notes = (
            _extract_inline_notes(text)
            if block_kind not in ("outline_block", "diagram")
            else []
        )

        blk: dict[str, Any] = {
            "block_id": bid,
            "section_id": sec_id,
            "block_kind": block_kind,
            "section_category": cur_category,
            "heading_path": _current_heading_path(),
            "line_start": line_start,
            "line_end": line_end,
            "text": text,
        }
        if extra:
            blk.update(extra)
        if inline_notes:
            blk["inline_notes"] = inline_notes
        blocks.append(blk)

        if cur_section is not None:
            if cur_section["first_block"] is None:
                cur_section["first_block"] = bid
                cur_section["block_indices"] = [idx, idx]
            else:
                cur_section["block_indices"][1] = idx
            cur_section["last_block"] = bid
            cur_section["char_count"] += len(text)
            cur_section["line_end"] = line_end
            if cur_category not in cur_section["categories"]:
                cur_section["categories"].append(cur_category)

    i = 0
    n = len(lines)
    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()

        if not stripped or _HR_RE.match(stripped):
            i += 1
            continue

        # Markdown headings (# .. ######): context only, never emitted as blocks
        hm = _HEADING_RE.match(stripped)
        if hm:
            level = len(hm.group(1))
            htext = hm.group(2).strip()
            _push_heading(level, htext)
            i += 1
            continue

        # Standalone bold subheading (e.g. "**καὶ的多重意義**")
        bold_sub = _is_standalone_bold_subheading(stripped)
        if bold_sub is not None:
            _push_heading(5, bold_sub)
            i += 1
            continue

        # Short subtitle directly under H1 before first H2 (e.g. "馬太福音 13 章釋經")
        if (
            cur_section is None
            and doc_title
            and not doc_subtitle
            and not blocks
            and len(stripped) <= 40
            and not stripped.endswith(("。", "？", "！", "?", "!"))
            and not stripped.startswith((">", "|", "```"))
            and not _LIST_ITEM_RE.match(raw_line)
        ):
            doc_subtitle = stripped
            i += 1
            continue

        # Embedded diagram image (e.g. human-curated SVG: "![alt](url)")
        im = _IMAGE_RE.match(stripped)
        if im:
            alt = im.group(1).strip()
            url = im.group(2).strip()
            origin = "editorial_svg" if url.lower().endswith(".svg") else "embedded_image"
            _add_block(
                "diagram",
                alt or Path(url).name,
                i + 1,
                i + 1,
                extra={"image_url": url, "alt": alt, "origin": origin},
            )
            i += 1
            continue

        # Fenced code block -> atomic outline_block (preserves indentation & internal blank lines)
        if _FENCE_RE.match(stripped):
            line_start = i + 1
            i += 1
            buf: list[str] = []
            while i < n and not _FENCE_RE.match(lines[i].strip()):
                buf.append(lines[i].rstrip())
                i += 1
            line_end = i + 1 if i < n else n
            if i < n:
                i += 1  # consume closing fence
            _add_block("outline_block", "\n".join(buf), line_start, line_end)
            continue

        # Markdown table -> atomic table block
        if stripped.startswith("|") and i + 1 < n and lines[i + 1].strip().startswith("|"):
            line_start = i + 1
            t_lines: list[str] = []
            while i < n and lines[i].strip().startswith("|"):
                t_lines.append(lines[i].strip())
                i += 1
            _add_block("table", "\n".join(t_lines), line_start, i)
            continue

        # Blockquote -> scripture_quote block
        if stripped.startswith(">"):
            line_start = i + 1
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_body = re.sub(r"^\s*>\s?", "", lines[i]).rstrip()
                q_lines.append(q_body)
                i += 1
            # Collapse trailing/leading empty lines inside blockquote while preserving internal breaks
            while q_lines and not q_lines[0].strip():
                q_lines.pop(0)
            while q_lines and not q_lines[-1].strip():
                q_lines.pop()
            _add_block("scripture_quote", "\n".join(q_lines), line_start, i)
            continue

        # List block (- / * / 1. items)
        if _LIST_ITEM_RE.match(raw_line):
            line_start = i + 1
            l_lines: list[str] = []
            while i < n:
                cur_raw = lines[i]
                cur_s = cur_raw.strip()
                if not cur_s:
                    break
                if (
                    _LIST_ITEM_RE.match(cur_raw)
                    or cur_raw.startswith(("  ", "\t"))
                ):
                    l_lines.append(cur_raw.rstrip())
                    i += 1
                else:
                    break
            _add_block("list_block", "\n".join(l_lines), line_start, i)
            continue

        # Regular prose paragraph
        line_start = i + 1
        p_lines: list[str] = [raw_line.rstrip()]
        i += 1
        while i < n:
            nxt_raw = lines[i]
            nxt = nxt_raw.strip()
            if not nxt:
                break
            if (
                _HEADING_RE.match(nxt)
                or _FENCE_RE.match(nxt)
                or _HR_RE.match(nxt)
                or _is_standalone_bold_subheading(nxt) is not None
                or _IMAGE_RE.match(nxt) is not None
                or nxt.startswith((">", "|"))
                or _LIST_ITEM_RE.match(nxt_raw)
            ):
                break
            p_lines.append(nxt_raw.rstrip())
            i += 1
        _add_block("prose", "\n".join(p_lines), line_start, i)

    return {
        "title": doc_title,
        "subtitle": doc_subtitle,
        "sections": sections,
        "blocks": blocks,
    }


def project_blocks_to_sentences(project_id: str, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project parsed blocks into sentence/atomic rows compatible with Fidelity & Round-trip."""
    rows: list[dict[str, Any]] = []
    for b in blocks:
        bid = b["block_id"]
        kind = b["block_kind"]
        text = b["text"]
        base_meta = {
            "source_id": project_id,
            "paragraph": bid,
            "time": "",
            "block_kind": kind,
            "section_id": b["section_id"],
            "section_category": b["section_category"],
            "heading_path": list(b["heading_path"]),
            "line_start": b["line_start"],
            "line_end": b["line_end"],
        }
        if kind == "prose":
            for idx, (sent_text, start, end) in enumerate(_split_prose_sentences(text), 1):
                rows.append(
                    {
                        **base_meta,
                        "sentence_id": f"{bid}#{idx:03d}",
                        "start": start,
                        "end": end,
                        "modality": "notes_prose",
                        "text": sent_text,
                    }
                )
        else:
            rows.append(
                {
                    **base_meta,
                    "sentence_id": f"{bid}#001",
                    "start": 0,
                    "end": len(text),
                    "modality": f"notes_{kind}",
                    "text": text,
                }
            )
    return rows


def _load_series_types(series_db_path: Path | None) -> dict[str, dict[str, Any]]:
    if series_db_path is None or not series_db_path.is_file():
        return {}
    raw = json.loads(series_db_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        return {}
    return {str(item.get("id")): item for item in raw if isinstance(item, dict) and item.get("id")}


def validate_notes_project_dir(
    project_dir: Path,
    *,
    series_db_path: Path | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Validate that ``project_dir`` is a true ``notes_manuscript`` (not a transcript view).

    Returns ``(resolved_project_dir, meta_dict)``. Raises ``FileNotFoundError`` or ``ValueError``
    on missing files or disallowed transcript editorial views.
    """
    raw_dir = Path(project_dir)
    if not raw_dir.exists():
        raise FileNotFoundError(f"Notes project directory not found: {raw_dir}")

    resolved_dir = raw_dir.resolve()
    if "transcripts_to_manuscript" in resolved_dir.parts:
        raise ValueError(
            f"Refusing transcript editorial view under transcripts_to_manuscript: {raw_dir.name}"
        )

    meta_path = resolved_dir / "meta.json"
    final_path = resolved_dir / "final.md"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing meta.json: {meta_path}")
    if not final_path.is_file():
        raise FileNotFoundError(f"Missing final.md: {final_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("project_type") == "transcript":
        raise ValueError(
            f"Refusing transcript editorial view (meta.project_type == 'transcript'): {raw_dir.name}"
        )

    series_id = str(meta.get("series_id") or "").strip()
    if series_id in EXCLUDED_TRANSCRIPT_SERIES_IDS:
        raise ValueError(
            f"Refusing excluded transcript study series ({series_id}): {raw_dir.name}"
        )

    db_path = series_db_path or (raw_dir.parent / "series_db.json")
    series_by_id = _load_series_types(db_path)
    if series_id and series_id in series_by_id:
        if series_by_id[series_id].get("project_type") == "transcript":
            raise ValueError(
                f"Refusing project from transcript series ({series_id}): {raw_dir.name}"
            )

    return resolved_dir, meta


def _attach_section_source_pages(
    project_dir: Path,
    sections: list[dict[str, Any]],
) -> None:
    """Deterministically attach original scanned page paths to each ``##`` section when available.

    Uses ``chunks_meta.json`` (``source_start_line``..``source_end_line``) paired with
    ``<!-- Page: ... -->`` markers in ``unified_source.md``. Does not import prose/tables from
    ``unified_source.md``; only records page anchors so downstream diagram crops stay linked.
    """
    chunks_path = project_dir / "chunks_meta.json"
    unified_path = project_dir / "unified_source.md"
    if not chunks_path.is_file() or not unified_path.is_file():
        return
    try:
        chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(chunks, list):
        return
    h2_chunks = [c for c in chunks if isinstance(c, dict) and c.get("level") == 2 and "source_start_line" in c]
    if len(h2_chunks) != len(sections):
        return

    page_at_line: list[str | None] = []
    cur_page: str | None = None
    for line in unified_path.read_text(encoding="utf-8").splitlines():
        pm = _PAGE_COMMENT_RE.match(line.strip())
        if pm:
            cur_page = pm.group(1).strip()
        page_at_line.append(cur_page)

    total_lines = len(page_at_line)
    for sec, chunk in zip(sections, h2_chunks):
        s_start = max(1, int(chunk["source_start_line"]))
        s_end = min(total_lines, int(chunk.get("source_end_line") or s_start))
        pages: list[str] = []
        for ln in range(s_start, s_end + 1):
            p = page_at_line[ln - 1]
            if p and p not in pages:
                pages.append(p)
        if pages:
            sec["source_pages"] = pages


def build_notes_source_package(
    project_dir: Path,
    *,
    series_db_path: Path | None = None,
) -> dict[str, Any]:
    """Build a SHA-bound ``notes_source_v1`` package from a ``notes_to_surmon`` project directory."""
    raw_dir = Path(project_dir)
    resolved_dir, meta = validate_notes_project_dir(raw_dir, series_db_path=series_db_path)

    source_path = resolved_dir / "final.md"
    raw_bytes = source_path.read_bytes()
    if not raw_bytes.strip():
        raise ValueError(f"Empty final.md: {source_path}")

    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    parsed = parse_notes_markdown(raw_bytes.decode("utf-8"))
    _attach_section_source_pages(resolved_dir, parsed["sections"])

    # Per backend/pipeline/source_keys.py, a notes manuscript's canonical key is its directory name.
    project_id = raw_dir.name
    series_id = meta.get("series_id")
    source_url = (
        f"/resources/notes_to_manuscript_series/{series_id}/{project_id}"
        if series_id
        else None
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "source_type": SOURCE_TYPE,
        "has_audio": False,
        "project_id": project_id,
        "meta_id": meta.get("id") or project_id,
        "series_id": series_id,
        "lecture_id": meta.get("lecture_id"),
        "project_type": meta.get("project_type") or "sermon_note",
        "bible_verse": meta.get("bible_verse"),
        "source_url": source_url,
        "title": meta.get("title") or parsed["title"] or project_id,
        "doc_title": parsed["title"],
        "doc_subtitle": parsed["subtitle"],
        "file": str(source_path),
        "file_sha256": file_sha256,
        "source_pages": list(meta.get("pages") or []),
        "sections": parsed["sections"],
        "blocks": parsed["blocks"],
    }


def discover_notes_projects(
    notes_root: Path,
    *,
    series_id: str = MATTHEW_NOTES_SERIES_ID,
) -> dict[str, Any]:
    """List valid ``notes_manuscript`` projects in a series and explicitly report excluded items."""
    notes_root = Path(notes_root)
    series_db_path = notes_root / "series_db.json"
    if not series_db_path.is_file():
        raise FileNotFoundError(f"Missing series_db.json: {series_db_path}")

    series_by_id = _load_series_types(series_db_path)
    series = series_by_id.get(series_id)
    if series is None:
        raise ValueError(f"Series not found in series_db.json: {series_id}")
    if series_id in EXCLUDED_TRANSCRIPT_SERIES_IDS or series.get("project_type") == "transcript":
        raise ValueError(f"Refusing transcript series as notes_manuscript source: {series_id}")

    included: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for lecture in series.get("lectures") or []:
        lecture_id = lecture.get("id")
        lecture_title = lecture.get("title") or ""
        for pid in lecture.get("project_ids") or []:
            proj_dir = notes_root / pid
            try:
                resolved_dir, meta = validate_notes_project_dir(
                    proj_dir, series_db_path=series_db_path
                )
            except (FileNotFoundError, ValueError) as exc:
                excluded.append(
                    {
                        "project_id": pid,
                        "lecture_id": lecture_id,
                        "lecture_title": lecture_title,
                        "reason": str(exc),
                    }
                )
                continue
            included.append(
                {
                    "project_id": pid,
                    "project_dir": str(proj_dir),
                    "resolved_dir": str(resolved_dir),
                    "lecture_id": lecture_id,
                    "lecture_title": lecture_title,
                    "title": meta.get("title") or pid,
                    "bible_verse": meta.get("bible_verse"),
                    "project_type": meta.get("project_type") or "sermon_note",
                }
            )

    return {
        "series_id": series_id,
        "series_title": series.get("title") or "",
        "included": included,
        "excluded": excluded,
    }
