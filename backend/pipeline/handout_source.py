"""Deterministic parser and SHA-bound source projector for scanned exegesis handouts (#986).

Reads ``notes_to_surmon/<project_id>/unified_source.md`` + ``meta.json`` (rejecting
``project_type == "transcript"`` editorial views), strips printed page headers, joins
cross-page broken lines while preserving multi-page anchors, separates printed body
(``layer="printed"``) from handwritten margin annotations (``layer="margin_note"``),
and preserves Markdown tables and explicit logic outlines as atomic evidence blocks.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "handout_source_v1"

_PAGE_COMMENT_RE = re.compile(r"^<!--\s*Page:\s*(.+?)\s*-->$")
_PAGE_NUM_IN_PATH_RE = re.compile(r"p0*(\d+)")
# Printed header like: "希伯來書　　　王守仁　　　27" or "# 希伯來書"
_PAGE_HEADER_RE = re.compile(r"^[^\s#]+[\s\u3000]+王守仁[\s\u3000]+\d+\s*$")
_EDITORIAL_FIX_RE = re.compile(r"^\[頁邊筆記修正[：:](.+?)\]\s*$")
_MARGIN_HEADER_RE = re.compile(r"^>\s*\*\*【頁首/頁邊筆記整合】\*\*\s*$")
_INLINE_SUPPLEMENT_RE = re.compile(r"➡️\s*\*?\[補充[：:](.+?)\]\*?")
_BARE_BOOK_HEADER_RE = re.compile(r"^#\s*[一-龥]{2,8}\s*$")
_VERSE_REF_HEADER_RE = re.compile(r"^\*{0,2}(?:[一-龥]{1,6}\s*\d+:\d+[a-z]?(?:[-–—]\d+[:\d]*[a-z]?)?)\*{0,2}\s*$")
_LOGIC_HEADER_RE = re.compile(r"^\*{0,2}.*(?:的邏輯|的思想進展)[：:]?\*{0,2}\s*$")
_GREEK_HEBREW_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff\u0590-\u05ff]")


def _extract_page_num(page_path: str) -> int | None:
    m = _PAGE_NUM_IN_PATH_RE.search(page_path)
    return int(m.group(1)) if m else None


def _extract_inline_notes(text: str) -> tuple[str, list[dict[str, str]]]:
    """Extract inline handwritten supplements (➡️ *[補充：...]*) and parenthetical Greek/Hebrew notes.

    Keeps inline ``➡️ *[補充：...]*`` in place on its exact line (rewritten as ``[頁邊補充：...]``)
    so downstream Fidelity verification sees which exact line/item the supplement attaches to.
    """
    notes: list[dict[str, str]] = []
    for m in _INLINE_SUPPLEMENT_RE.finditer(text):
        notes.append({"kind": "margin_supplement", "text": m.group(1).strip()})
    cleaned = _INLINE_SUPPLEMENT_RE.sub(lambda m: f" [頁邊補充：{m.group(1).strip()}]", text)
    # Detect parenthetical notes containing Greek/Hebrew + Chinese exegetical explanation
    for m in re.finditer(r"\(([^()]{4,140})\)", cleaned):
        inner = m.group(1).strip()
        if _GREEK_HEBREW_RE.search(inner) and re.search(r"[\u4e00-\u9fff]", inner):
            notes.append({"kind": "parenthetical_exegetical", "text": inner})
    return cleaned, notes


def parse_handout_markdown(markdown_text: str) -> dict[str, Any]:
    """Parse ``unified_source.md`` into structured, page-anchored blocks."""
    lines = markdown_text.splitlines()
    blocks: list[dict[str, Any]] = []
    editorial_notes: list[dict[str, Any]] = []
    pages_seen: list[dict[str, Any]] = []
    page_by_path: dict[str, dict[str, Any]] = {}

    cur_page_num: int | None = None
    cur_page_image: str | None = None
    just_saw_page_break = False

    def _record_page(rel_path: str) -> None:
        nonlocal cur_page_num, cur_page_image, just_saw_page_break
        cur_page_image = rel_path
        cur_page_num = _extract_page_num(rel_path)
        just_saw_page_break = True
        if rel_path not in page_by_path:
            entry = {"page_num": cur_page_num, "page_image": rel_path}
            page_by_path[rel_path] = entry
            pages_seen.append(entry)

    def _add_block(
        block_kind: str,
        layer: str,
        raw_text: str,
        pages: list[int],
        images: list[str],
        *,
        heading: str | None = None,
    ) -> None:
        cleaned, inline_notes = _extract_inline_notes(raw_text.strip())
        if not cleaned and not inline_notes:
            return
        bid = f"B{len(blocks) + 1:03d}"
        blk: dict[str, Any] = {
            "block_id": bid,
            "block_kind": block_kind,
            "layer": layer,
            "pages": pages,
            "page_images": images,
            "text": cleaned,
        }
        if heading:
            blk["heading"] = heading
        if inline_notes:
            blk["inline_notes"] = inline_notes
        blocks.append(blk)

    i = 0
    n = len(lines)
    doc_title: str | None = None

    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()

        if not stripped:
            i += 1
            continue

        # Document title before first page marker
        if cur_page_image is None and stripped.startswith("# "):
            doc_title = stripped[2:].strip()
            i += 1
            continue

        # Page boundary marker
        pm = _PAGE_COMMENT_RE.match(stripped)
        if pm:
            _record_page(pm.group(1).strip())
            i += 1
            continue

        # Printed page header (e.g. "希伯來書   王守仁   27") or bare "# 希伯來書"
        if _PAGE_HEADER_RE.match(stripped) or _BARE_BOOK_HEADER_RE.match(stripped):
            i += 1
            continue
        if just_saw_page_break and stripped == "---":
            i += 1
            continue

        # Editorial OCR correction note: [頁邊筆記修正：...]
        em = _EDITORIAL_FIX_RE.match(stripped)
        if em:
            editorial_notes.append(
                {"page_num": cur_page_num, "page_image": cur_page_image, "note": em.group(1).strip()}
            )
            i += 1
            continue

        p_list = [cur_page_num] if cur_page_num is not None else []
        img_list = [cur_page_image] if cur_page_image else []

        # Handwritten top/margin note block (> **【頁首/頁邊筆記整合】** ...)
        if _MARGIN_HEADER_RE.match(stripped):
            just_saw_page_break = False
            buf: list[str] = []
            i += 1
            while i < n and lines[i].strip().startswith(">"):
                body = lines[i].strip().lstrip(">").strip()
                if body:
                    buf.append(body)
                i += 1
            _add_block("margin_note", "margin_note", "\n".join(buf), p_list, img_list, heading="頁首/頁邊筆記整合")
            continue

        # Markdown table block
        if stripped.startswith("|") and i + 1 < n and lines[i + 1].strip().startswith("|"):
            just_saw_page_break = False
            t_lines: list[str] = []
            while i < n and lines[i].strip().startswith("|"):
                t_lines.append(lines[i].strip())
                i += 1
            _add_block("table", "printed", "\n".join(t_lines), p_list, img_list)
            continue

        # Explicit logic outline / progression block ("來 4:1-11 的邏輯：", "來 3:1-4:14 的思想進展：")
        if _LOGIC_HEADER_RE.match(stripped):
            just_saw_page_break = False
            header = stripped.strip("* ")
            o_lines: list[str] = [stripped]
            i += 1
            while i < n:
                nxt = lines[i].strip()
                if not nxt:
                    # Peek ahead: progression blocks may have blank lines between verse entries with ✓
                    j = i + 1
                    while j < n and not lines[j].strip():
                        j += 1
                    if j < n and (
                        lines[j].strip().startswith(("*", "-", "✓"))
                        or (_VERSE_REF_HEADER_RE.match(lines[j].strip()) and j + 1 < n and lines[j + 1].strip().startswith("✓"))
                    ):
                        i = j
                        continue
                    break
                if _PAGE_COMMENT_RE.match(nxt) or _PAGE_HEADER_RE.match(nxt):
                    break
                if nxt.startswith(("*", "-", "✓")) or _VERSE_REF_HEADER_RE.match(nxt):
                    o_lines.append(lines[i].rstrip())
                    i += 1
                else:
                    break
            _add_block("logic_outline", "printed", "\n".join(o_lines), p_list, img_list, heading=header)
            continue

        # Cross-page continuation: if the previous block ended right before a page break on a bare
        # verse header (e.g. "申 3:20") or an incomplete sentence without terminal punctuation,
        # attach the first prose line of the new page to that block and record both page numbers.
        if just_saw_page_break and blocks and blocks[-1]["layer"] == "printed" and blocks[-1]["block_kind"] == "prose":
            prev = blocks[-1]
            prev_text = prev["text"].rstrip()
            ends_dangling = (
                bool(_VERSE_REF_HEADER_RE.match(prev_text.splitlines()[-1].strip()))
                or prev_text.endswith(("．", "、", "，", "：", ":"))
            )
            if ends_dangling and not stripped.startswith((">", "|", "#")) and not _VERSE_REF_HEADER_RE.match(stripped):
                cleaned_cont, extra_notes = _extract_inline_notes(stripped)
                prev["text"] = f"{prev_text}\n{cleaned_cont}"
                if cur_page_num is not None and cur_page_num not in prev["pages"]:
                    prev["pages"].append(cur_page_num)
                if cur_page_image and cur_page_image not in prev["page_images"]:
                    prev["page_images"].append(cur_page_image)
                if extra_notes:
                    prev.setdefault("inline_notes", []).extend(extra_notes)
                just_saw_page_break = False
                i += 1
                continue

        just_saw_page_break = False

        # Blockquote scripture / juxtaposed LXX block
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            _add_block("scripture_quote", "printed", "\n".join(q_lines).strip(), p_list, img_list)
            continue

        # Regular paragraph / bullet cluster
        p_lines: list[str] = [lines[i].rstrip()]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if not nxt:
                break
            if (
                _PAGE_COMMENT_RE.match(nxt)
                or _PAGE_HEADER_RE.match(nxt)
                or _EDITORIAL_FIX_RE.match(nxt)
                or _MARGIN_HEADER_RE.match(nxt)
                or _LOGIC_HEADER_RE.match(nxt)
                or nxt.startswith((">", "|"))
            ):
                break
            p_lines.append(lines[i].rstrip())
            i += 1
        _add_block("prose", "printed", "\n".join(p_lines), p_list, img_list)

    return {
        "title": doc_title or "",
        "pages": pages_seen,
        "blocks": blocks,
        "editorial_notes": editorial_notes,
    }


def build_handout_source_package(project_dir: Path) -> dict[str, Any]:
    """Build a SHA-bound ``handout_source_v1`` package from a ``notes_to_surmon`` handout directory."""
    project_dir = Path(project_dir).resolve()
    meta_path = project_dir / "meta.json"
    source_path = project_dir / "unified_source.md"
    if not meta_path.exists():
        raise FileNotFoundError(f"Missing meta.json: {meta_path}")
    if not source_path.exists():
        raise FileNotFoundError(f"Missing unified_source.md: {source_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("project_type") == "transcript":
        raise ValueError(f"Refusing transcript editorial view as handout source: {project_dir.name}")

    raw_bytes = source_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    parsed = parse_handout_markdown(raw_bytes.decode("utf-8"))

    return {
        "schema_version": SCHEMA_VERSION,
        "source_type": "exegesis_handout",
        "has_audio": False,
        "project_id": meta.get("id") or project_dir.name,
        "series_id": meta.get("series_id"),
        "title": meta.get("title") or parsed["title"] or project_dir.name,
        "file": str(source_path),
        "file_sha256": file_sha256,
        "pages": parsed["pages"],
        "blocks": parsed["blocks"],
        "editorial_notes": parsed["editorial_notes"],
    }
