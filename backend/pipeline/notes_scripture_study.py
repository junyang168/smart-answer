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


def _cjk_bigrams(text: str) -> set[str]:
    chars = re.findall(r"[\u4e00-\u9fff]|[a-zA-Z]{2,}", (text or "").lower())
    out: set[str] = set()
    cjk_run: list[str] = []
    for tok in chars:
        if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
            cjk_run.append(tok)
        else:
            if len(cjk_run) >= 2:
                out.update("".join(cjk_run[i : i + 2]) for i in range(len(cjk_run) - 1))
            cjk_run = []
            out.add(tok)
    if len(cjk_run) >= 2:
        out.update("".join(cjk_run[i : i + 2]) for i in range(len(cjk_run) - 1))
    return out


def _verse_iou(a: tuple[int, int], b: tuple[int, int]) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)
    if inter == 0:
        return 0.0
    union = max(a[1], b[1]) - min(a[0], b[0]) + 1
    return inter / max(1, union)


def _match_existing_entry(
    note_entry: dict[str, Any],
    existing_entries: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Find an existing audio entry covering the same passage & topic so we attach rather than duplicate."""
    nv = (int(note_entry["verses"][0]), int(note_entry["verses"][1]))
    n_grams = _cjk_bigrams(f"{note_entry.get('title', '')} {note_entry.get('intro', '')}")
    best: Optional[tuple[float, dict[str, Any]]] = None
    for ex in existing_entries:
        ev_raw = ex.get("verses")
        if not ev_raw or len(ev_raw) != 2:
            continue
        ev = (int(ev_raw[0]), int(ev_raw[1]))
        iou = _verse_iou(nv, ev)
        if iou <= 0.0:
            continue
        e_grams = _cjk_bigrams(f"{ex.get('title', '')} {ex.get('intro', '')}")
        overlap = len(n_grams & e_grams)
        # Require either strong verse overlap + topic overlap, or high semantic overlap inside overlapping verses.
        score = iou * 2.0 + min(3.0, overlap * 0.5)
        if (iou >= 0.5 and overlap >= 1) or overlap >= 3:
            if best is None or score > best[0]:
                best = (score, ex)
    return best[1] if best is not None else None


def extract_notes_entries(
    *,
    series_dir: Path,
    chapter: int,
    max_verse: int,
    source_label: str = "教授釋經筆記 · 馬太福音",
    id_prefix: str = "E",
    start_index: int = 1,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Extract scripture-study entries from a single ``notes_manuscript`` Reading Deck."""
    series_dir = Path(series_dir)
    deck = json.loads((series_dir / "reading_deck" / "reading_deck.json").read_text(encoding="utf-8"))
    seg = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))

    unit_meta = {u["unit_id"]: u for u in seg.get("units") or []}
    slides = deck.get("slides") or []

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
    for offset, grp in enumerate(unit_groups):
        e_idx = start_index + offset
        uid = grp["uid"]
        um = unit_meta.get(uid, {})
        raw_title = str(um.get("title") or "")
        unit_slides = grp["slides"]
        first_slide = unit_slides[0]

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
        if parsed is None:
            ua_path = series_dir / "units" / uid / "unit-argument.json"
            if ua_path.is_file():
                ua = json.loads(ua_path.read_text(encoding="utf-8"))
                opening = " ".join(s.get("text") or "" for s in (ua.get("sentences") or [])[:12])
                parsed = parse_chapter_verse_range(opening, chapter=chapter, max_verse=max_verse)
        if parsed is None:
            parsed = last_range
        else:
            last_range = parsed

        clean_title = _clean_section_title(raw_title, first_slide.get("tag") or "")
        notes_list = first_slide.get("reading_notes") or []
        intro = _first_sentence(notes_list[0] if notes_list else first_slide.get("callout") or "")

        entries.append(
            {
                "id": f"{id_prefix}{e_idx:03d}",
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
    return deck, entries


def build_notes_chapter_study(
    *,
    series_dir: Path | list[Path],
    book_code: str,
    book_slug: str,
    chapter: int,
    cuv_chapter_path: Path,
    source_label: str = "教授釋經筆記 · 馬太福音",
    overview_decks: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(chapter_json, unit_json)`` for ``web/private/scripture-study/`` (supports 1 or multiple notes series)."""
    series_dirs = [Path(series_dir)] if isinstance(series_dir, (str, Path)) else [Path(p) for p in series_dir]
    cuv_text: dict[str, str] = json.loads(Path(cuv_chapter_path).read_text(encoding="utf-8"))
    max_verse = max(int(k) for k in cuv_text.keys())

    all_entries: list[dict[str, Any]] = []
    deck_titles: list[str] = []
    for sdir in series_dirs:
        deck, entries = extract_notes_entries(
            series_dir=sdir,
            chapter=chapter,
            max_verse=max_verse,
            source_label=source_label,
            start_index=len(all_entries) + 1,
        )
        all_entries.extend(entries)
        if deck.get("deck_title"):
            deck_titles.append(str(deck["deck_title"]))

    combined_title = " · ".join(deck_titles) if deck_titles else f"第 {chapter} 章"
    primary_series = series_dirs[0].name
    unit_name = f"N{chapter:02d}"
    chapter_json: dict[str, Any] = {
        "book": book_code,
        "chapter": chapter,
        "units": [unit_name],
        "sections": [[1, max_verse, f"{book_slug}-{chapter}", combined_title]],
        "text": cuv_text,
    }
    if overview_decks:
        chapter_json["overview_decks"] = overview_decks

    unit_json: dict[str, Any] = {
        "book": book_code,
        "chapter": chapter,
        "first_verse": 1,
        "last_verse": max_verse,
        "series": primary_series,
        "unit": unit_name,
        "unit_revision": f"notes-reading-deck-{'+'.join(p.name for p in series_dirs)}",
        "slug": f"{book_slug}-{chapter}",
        "title": combined_title,
        "text": cuv_text,
        "entries": all_entries,
    }
    return chapter_json, unit_json


def merge_notes_into_existing_chapter(
    *,
    catalog_dir: Path,
    book_code: str,
    book_slug: str,
    chapter: int,
    series_dirs: list[Path],
    source_label: str = "教授釋經筆記 · 馬太福音",
    overview_series_dirs: Optional[list[Path]] = None,
) -> dict[str, Any]:
    """Merge ``notes_manuscript`` Reading Deck entries into an existing audio chapter without duplicate cards.

    - Matching entries attach ``reading_deck`` (or ``also_covered_by``) onto the existing audio card.
    - Distinct / finer-grained notes units are written to ``N<chapter:02d>.json`` and registered in the chapter.
    """
    catalog_dir = Path(catalog_dir)
    chapter_path = catalog_dir / f"{book_slug}-{chapter}.json"
    chapter_doc = json.loads(chapter_path.read_text(encoding="utf-8"))
    cuv_text: dict[str, str] = chapter_doc["text"]
    max_verse = max(int(k) for k in cuv_text.keys())

    unit_name = f"N{chapter:02d}"
    audio_unit_names = [u for u in (chapter_doc.get("units") or []) if u != unit_name]
    audio_unit_docs: dict[str, dict[str, Any]] = {}
    all_audio_entries: list[dict[str, Any]] = []
    for uname in audio_unit_names:
        upath = catalog_dir / f"{uname}.json"
        if not upath.is_file():
            continue
        udoc = json.loads(upath.read_text(encoding="utf-8"))
        # Idempotent reset of previously attached notes reading_deck / also_covered_by links from notes-matthew-*.
        for e in udoc.get("entries") or []:
            if isinstance(e.get("reading_deck"), dict) and str(e["reading_deck"].get("series", "")).startswith("notes-"):
                e.pop("reading_deck", None)
            if isinstance(e.get("also_covered_by"), list):
                kept = [
                    x for x in e["also_covered_by"]
                    if not (isinstance(x.get("reading_deck"), dict) and str(x["reading_deck"].get("series", "")).startswith("notes-"))
                ]
                if kept:
                    e["also_covered_by"] = kept
                else:
                    e.pop("also_covered_by", None)
            all_audio_entries.append(e)
        audio_unit_docs[uname] = udoc

    attached_count = 0
    standalone_entries: list[dict[str, Any]] = []
    deck_titles: list[str] = []
    for sdir in series_dirs:
        deck, entries = extract_notes_entries(
            series_dir=Path(sdir),
            chapter=chapter,
            max_verse=max_verse,
            source_label=source_label,
            id_prefix=f"N{chapter:02d}E",
            start_index=len(standalone_entries) + 1,
        )
        if deck.get("deck_title"):
            deck_titles.append(str(deck["deck_title"]))
        for ne in entries:
            match = _match_existing_entry(ne, all_audio_entries)
            if match is not None:
                if "reading_deck" not in match:
                    match["reading_deck"] = ne["reading_deck"]
                else:
                    extras = match.setdefault("also_covered_by", [])
                    extras.append(
                        {
                            "source": source_label,
                            "label": f"圖文精讀 · {ne['title'][:18]}",
                            "reading_deck": ne["reading_deck"],
                        }
                    )
                attached_count += 1
            else:
                ne["id"] = f"N{chapter:02d}E{len(standalone_entries) + 1:03d}"
                standalone_entries.append(ne)

    for uname, udoc in audio_unit_docs.items():
        (catalog_dir / f"{uname}.json").write_text(
            json.dumps(udoc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    unit_path = catalog_dir / f"{unit_name}.json"
    if standalone_entries:
        unit_json = {
            "book": book_code,
            "chapter": chapter,
            "first_verse": 1,
            "last_verse": max_verse,
            "series": Path(series_dirs[0]).name,
            "unit": unit_name,
            "unit_revision": f"notes-reading-deck-{'+'.join(Path(p).name for p in series_dirs)}",
            "slug": f"{book_slug}-{chapter}",
            "title": " · ".join(deck_titles) if deck_titles else f"第 {chapter} 章（釋經筆記補遺）",
            "text": cuv_text,
            "entries": standalone_entries,
        }
        unit_path.write_text(json.dumps(unit_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if unit_name not in chapter_doc["units"]:
            chapter_doc["units"].append(unit_name)
    else:
        if unit_name in chapter_doc["units"]:
            chapter_doc["units"].remove(unit_name)
        if unit_path.exists():
            unit_path.unlink()

    if overview_series_dirs:
        ov_decks = []
        for odir in overview_series_dirs:
            odir = Path(odir)
            ov = json.loads((odir / "reading_deck" / "reading_deck.json").read_text(encoding="utf-8"))
            ov_decks.append(
                {
                    "title": ov.get("deck_title") or odir.name,
                    "subtitle": ov.get("subtitle") or "",
                    "series": odir.name,
                    "slide_count": len(ov.get("slides") or []),
                }
            )
        chapter_doc["overview_decks"] = ov_decks

    chapter_path.write_text(json.dumps(chapter_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "chapter": chapter,
        "attached_to_audio": attached_count,
        "standalone_notes_entries": len(standalone_entries),
        "overview_decks": len(chapter_doc.get("overview_decks") or []),
    }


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
