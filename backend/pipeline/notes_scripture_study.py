"""Deterministic Scripture Study catalog builder for ``notes_manuscript`` Visual Reading Decks (#999).

Generates ``web/private/scripture-study/<book>-<chapter>.json`` and its unit file
``N<chapter:02d>.json`` from a verified ``unit_argument_series/<series_id>`` containing
``reading_deck/reading_deck.json``, ``segmentation.json``, and local CUV verse JSON.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Optional

from backend.pipeline.notes_reading_deck_renderer import _clean_section_title

# Require explicit Matthew book prefix when book-prefixed; never match another book like 林後 4:4 or 賽 7:14.
_EXPLICIT_MAT_VERSE_RE = re.compile(
    r"(?:馬太福音|马太福音|太)\s*(?P<chap>\d+)\s*[:：]\s*(?P<start>\d+)(?:\s*[-–—~～]\s*(?:(?P<end_chap>\d+)\s*[:：]\s*)?(?P<end>\d+))?"
)
_BARE_VERSE_RE = re.compile(
    r"(?P<chap>\d+)\s*[:：]\s*(?P<start>\d+)(?:\s*[-–—~～]\s*(?:(?P<end_chap>\d+)\s*[:：]\s*)?(?P<end>\d+))?"
)


def parse_chapter_verse_range(
    text: str,
    *,
    chapter: int,
    max_verse: int,
    allow_bare: bool = False,
) -> Optional[tuple[int, int]]:
    """Extract a ``(start, end)`` verse range belonging to ``chapter`` from text.

    Matches explicit Matthew prefixes (``太 1:18–21``) by default, and optionally bare
    ``1:1-17`` when ``allow_bare=True`` (still refusing matches preceded by another book name).
    """
    src = text or ""
    patterns = (
        [(_EXPLICIT_MAT_VERSE_RE, False), (_BARE_VERSE_RE, True)]
        if allow_bare
        else [(_EXPLICIT_MAT_VERSE_RE, False)]
    )
    for pat, is_bare in patterns:
        for match in pat.finditer(src):
            if int(match.group("chap")) != chapter:
                continue
            if is_bare:
                before = src[: match.start()].rstrip()
                if before and re.search(r"[A-Za-z\u4e00-\u9fff]$", before):
                    continue
            start = max(1, min(max_verse, int(match.group("start"))))
            end_raw = match.group("end")
            end_chap = match.group("end_chap")
            if end_raw is None:
                end = start
            elif end_chap is not None and int(end_chap) != chapter:
                end = max_verse
            else:
                end = max(start, min(max_verse, int(end_raw)))
            return (start, end)
    return None


def _first_sentence(text: str, limit: int = 120) -> str:
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", (text or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return ""
    for sep in ("。", "！", "？"):
        idx = cleaned.find(sep)
        if 0 < idx <= limit:
            return cleaned[: idx + 1]
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def build_notes_chapter_study(
    *,
    series_dir: Path,
    book_code: str,
    book_slug: str,
    chapter: int,
    cuv_chapter_path: Path,
    source_label: str = "教授釋經筆記 · 馬太福音",
    overview_decks: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(chapter_json, unit_json)`` for ``web/private/scripture-study/``."""
    series_dir = Path(series_dir)
    deck = json.loads((series_dir / "reading_deck" / "reading_deck.json").read_text(encoding="utf-8"))
    seg = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))
    cuv_text: dict[str, str] = json.loads(Path(cuv_chapter_path).read_text(encoding="utf-8"))
    max_verse = max(int(k) for k in cuv_text.keys())

    unit_meta = {u["unit_id"]: u for u in seg.get("units") or []}
    slides = deck.get("slides") or []

    # Group slides by source_unit_id preserving deck order.
    unit_groups: list[dict[str, Any]] = []
    by_uid: dict[str, dict[str, Any]] = {}
    for idx, sl in enumerate(slides):
        uid = sl["source_unit_id"]
        if uid not in by_uid:
            grp = {
                "uid": uid,
                "first_slide_1based": idx + 1,
                "slide_count": 0,
                "slides": [],
            }
            by_uid[uid] = grp
            unit_groups.append(grp)
        by_uid[uid]["slide_count"] += 1
        by_uid[uid]["slides"].append(sl)

    entries: list[dict[str, Any]] = []
    last_range: tuple[int, int] = (1, max_verse)
    for e_idx, grp in enumerate(unit_groups, start=1):
        uid = grp["uid"]
        um = unit_meta.get(uid, {})
        raw_title = str(um.get("title") or "")
        unit_slides = grp["slides"]
        first_slide = unit_slides[0]

        # 1. Explicit Matthew ref (or bare ref in title) across title, slide tags, and reading notes.
        parsed = parse_chapter_verse_range(raw_title, chapter=chapter, max_verse=max_verse, allow_bare=True)
        if parsed is None:
            for sl in unit_slides:
                parsed = (
                    parse_chapter_verse_range(str(sl.get("tag") or ""), chapter=chapter, max_verse=max_verse)
                    or parse_chapter_verse_range(str(sl.get("title") or ""), chapter=chapter, max_verse=max_verse)
                    or parse_chapter_verse_range(" ".join(sl.get("reading_notes") or []), chapter=chapter, max_verse=max_verse)
                )
                if parsed is not None:
                    break
        # 2. Fallback: explicit Matthew ref in the unit's opening unit-argument sentences.
        if parsed is None:
            ua_path = series_dir / "units" / uid / "unit-argument.json"
            if ua_path.is_file():
                ua = json.loads(ua_path.read_text(encoding="utf-8"))
                opening = " ".join(s.get("text") or "" for s in (ua.get("sentences") or [])[:12])
                parsed = parse_chapter_verse_range(opening, chapter=chapter, max_verse=max_verse)
        # 3. Monotonic thematic continuation fallback: stay anchored with the previous unit.
        if parsed is None:
            parsed = last_range
        else:
            last_range = parsed

        clean_title = _clean_section_title(raw_title, first_slide.get("tag") or "")
        notes_list = first_slide.get("reading_notes") or []
        intro = _first_sentence(notes_list[0] if notes_list else first_slide.get("callout") or "")

        entries.append(
            {
                "id": f"E{e_idx:03d}",
                "title": clean_title or first_slide.get("title") or f"第 {e_idx} 段",
                "intro": intro,
                "verses": [parsed[0], parsed[1]],
                "extension_of": "",
                "source": source_label,
                "unit_label": clean_title,
                "reading_deck": {
                    "series": series_dir.name,
                    "slide": grp["first_slide_1based"],
                    "slide_count": grp["slide_count"],
                },
            }
        )

    unit_name = f"N{chapter:02d}"
    chapter_json: dict[str, Any] = {
        "book": book_code,
        "chapter": chapter,
        "units": [unit_name],
        "sections": [[1, max_verse, f"{book_slug}-{chapter}", deck.get("deck_title") or f"第 {chapter} 章"]],
        "text": cuv_text,
    }
    if overview_decks:
        chapter_json["overview_decks"] = overview_decks

    unit_json: dict[str, Any] = {
        "book": book_code,
        "chapter": chapter,
        "first_verse": 1,
        "last_verse": max_verse,
        "series": series_dir.name,
        "unit": unit_name,
        "unit_revision": f"notes-reading-deck-{series_dir.name}",
        "slug": f"{book_slug}-{chapter}",
        "title": deck.get("deck_title") or f"第 {chapter} 章",
        "text": cuv_text,
        "entries": entries,
    }
    return chapter_json, unit_json


def write_notes_chapter_study(
    *,
    series_dir: Path,
    catalog_dir: Path,
    book_code: str,
    book_slug: str,
    chapter: int,
    cuv_chapter_path: Path,
    source_label: str = "教授釋經筆記 · 馬太福音",
    overview_decks: Optional[list[dict[str, Any]]] = None,
) -> tuple[Path, Path]:
    chapter_json, unit_json = build_notes_chapter_study(
        series_dir=series_dir,
        book_code=book_code,
        book_slug=book_slug,
        chapter=chapter,
        cuv_chapter_path=cuv_chapter_path,
        source_label=source_label,
        overview_decks=overview_decks,
    )
    catalog_dir = Path(catalog_dir)
    chapter_path = catalog_dir / f"{book_slug}-{chapter}.json"
    unit_path = catalog_dir / f"N{chapter:02d}.json"
    chapter_path.write_text(json.dumps(chapter_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    unit_path.write_text(json.dumps(unit_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return chapter_path, unit_path


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Write scripture-study JSON for a notes_manuscript reading deck")
    parser.add_argument("--series-dir", type=Path, required=True)
    parser.add_argument("--catalog-dir", type=Path, required=True)
    parser.add_argument("--book-code", default="MAT")
    parser.add_argument("--book-slug", default="matthew")
    parser.add_argument("--chapter", type=int, required=True)
    parser.add_argument("--cuv-chapter", type=Path, required=True)
    parser.add_argument("--overview-series", type=Path, default=None)
    args = parser.parse_args(argv)

    overview_decks = None
    if args.overview_series is not None:
        ov_deck = json.loads((args.overview_series / "reading_deck" / "reading_deck.json").read_text(encoding="utf-8"))
        overview_decks = [
            {
                "title": ov_deck.get("deck_title") or "全書結構總覽",
                "subtitle": ov_deck.get("subtitle") or "",
                "series": args.overview_series.name,
                "slide_count": len(ov_deck.get("slides") or []),
            }
        ]

    ch_path, u_path = write_notes_chapter_study(
        series_dir=args.series_dir,
        catalog_dir=args.catalog_dir,
        book_code=args.book_code,
        book_slug=args.book_slug,
        chapter=args.chapter,
        cuv_chapter_path=args.cuv_chapter,
        overview_decks=overview_decks,
    )
    print(json.dumps({"chapter_path": str(ch_path), "unit_path": str(u_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
