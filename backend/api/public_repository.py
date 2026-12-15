"""文库入口：按书卷、来源、章找他的讲道。

方案见 `docs/wang-knowledge-platform/30-authoring/repository_book_source_navigation_solution.md`。

三层：书卷 + 来源 → 这卷书的各章 → 一章（有按章页面的进按章页面）。

- **来源是讲道所属的机构**，读讲道目录每篇的 `source_organization`；没有记下机构
  的，用目录的类别标签。来源清单从数据汇总，不写死——负责人：来源以后还会增加。
- 一篇讲道归哪卷书、哪一章，看目录的 `canonical_scriptures`（它的主要经文），不
  看 `books`——`books` 是提到过的书卷，哥林多前书因此有 124 篇。
- 釋經筆記读马太福音来源地图里 `notes_to_manuscript` 的条目。

现读现算：目录两百来篇，一次遍历不到一秒。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from backend.api.scripture import BOOK_TO_OSIS, CHINESE_BOOKS

router = APIRouter(prefix="/public/repository", tags=["public-repository"])

#: 笔记这个来源的显示名（负责人 2026-11-04）。
NOTES = "教授釋經筆記"

_SLUG_OF_OSIS = {osis: alias.lower() for alias, osis in BOOK_TO_OSIS.items()}
_ORDER = {slug: index for index, (slug, _) in enumerate(CHINESE_BOOKS)}
_NAME = dict(CHINESE_BOOKS)
#: 和合本前 39 卷是旧约。
_OLD_TESTAMENT = {slug for slug, _ in CHINESE_BOOKS[:39]}
_OSIS_CHAPTER = re.compile(r"^(?P<book>[1-3]?[A-Za-z]+)\.(?P<chapter>\d+)")


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def source_of(record: dict[str, Any]) -> str:
    """讲道属于哪个来源：记下的机构，否则类别标签。"""

    return str(record.get("source_organization") or record.get("source_category_label") or "來源待確認")


def _chapters(record: dict[str, Any]) -> set[tuple[str, int]]:
    out: set[tuple[str, int]] = set()
    for osis in record.get("canonical_scriptures") or []:
        match = _OSIS_CHAPTER.match(str(osis))
        if not match:
            continue
        slug = _SLUG_OF_OSIS.get(match["book"])
        if slug:
            out.add((slug, int(match["chapter"])))
    return out


def items(catalog: dict[str, Any], coverage: dict[str, Any]) -> list[dict[str, Any]]:
    """每一份材料：来源、标题、链接、讲到的（书卷, 章）。"""

    out = []
    for record in catalog.get("records") or []:
        chapters = _chapters(record)
        if not chapters:
            continue
        transcript_id = str(record.get("transcript_id") or "")
        out.append({
            "source": source_of(record),
            "kind": "sermon",
            "id": transcript_id,
            "title": str(record.get("title") or transcript_id),
            "date": record.get("deliver_date"),
            "series_id": record.get("series_id"),
            "series_order": record.get("series_order"),
            "scripture": (record.get("catalog_primary_passage") or {}).get("display"),
            "href": f"/resources/sermons/{quote(transcript_id, safe='')}",
            "chapters": chapters,
        })
    for entry in coverage.get("source_directory") or []:
        if entry.get("source_category") != "notes_to_manuscript":
            continue
        assigned = entry.get("assigned_chapters") or []
        if not assigned and not (entry.get("lecture_title") and entry.get("source_url")):
            continue
        out.append({
            "source": NOTES,
            "kind": "notes",
            "id": str(entry.get("source_id") or ""),
            "title": str(entry.get("title") or "").strip(),
            "date": None,
            "href": entry.get("source_url"),
            "chapters": {("mat", int(chapter)) for chapter in assigned},
            "lecture_title": entry.get("lecture_title"),
        })
    return out


def _count(materials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_source: dict[str, int] = {}
    for item in materials:
        by_source[item["source"]] = by_source.get(item["source"], 0) + 1
    return [
        {"name": name, "count": count, "unit": "講" if name == NOTES else "篇"}
        for name, count in sorted(by_source.items(), key=lambda pair: -pair[1])
    ]


def books(materials: list[dict[str, Any]]) -> dict[str, Any]:
    """第一层：来源清单，和有材料的书卷（各来源各几篇）。"""

    by_book: dict[str, list[dict[str, Any]]] = {}
    for item in materials:
        for slug in {slug for slug, _ in item["chapters"]}:
            by_book.setdefault(slug, []).append(item)
    return {
        "sources": _count(materials),
        "books": [
            {
                "slug": slug,
                "name": _NAME[slug],
                "testament": "old" if slug in _OLD_TESTAMENT else "new",
                "sources": _count(by_book[slug]),
            }
            for slug in sorted(by_book, key=lambda slug: _ORDER.get(slug, 999))
        ],
    }


def chapter_pages() -> dict[tuple[str, int], dict[str, Any]]:
    """有按章页面的章，和只有按段落原声页的章。"""

    from backend.api.config import DATA_BASE_PATH
    from backend.pipeline import chapter_material, original_audio_index
    from backend.api.scripture import parse_reference

    pages: dict[tuple[str, int], dict[str, Any]] = {}
    for chapter in chapter_material.CHAPTERS.values():
        reference = parse_reference(chapter.passage)
        pages[(str(reference["slug"]).lower(), int(reference["chapter"]))] = {
            "kind": "chapter",
            "source": chapter.source,
            "passage": chapter.passage,
            # 书卷页每章一行写它讲什么；按章页面的标题就是这一句（负责人 2026-11-05）。
            "title": original_audio_index.passage_title(chapter.passage, Path(DATA_BASE_PATH)),
            # 全是录像就叫「逐節觀看」，否则「逐節聆聽」（负责人 2026-11-05）。
            "media": "video" if all(
                (found := original_audio_index.media_file(Path(DATA_BASE_PATH), lecture)) and found[1] == "video"
                for lecture in chapter.lectures
            ) else "audio",
        }
    for passage, label in original_audio_index.passages():
        reference = parse_reference(passage)
        key = (str(reference["slug"]).lower(), int(reference["chapter"]))
        if key in pages and pages[key]["kind"] == "chapter":
            continue
        page = pages.setdefault(key, {"kind": "passages", "source": "紐約靈命進深會", "passages": []})
        page["passages"].append({
            "passage": passage,
            "label": label,
            "href": f"{original_audio_index.PASSAGE_URL_PREFIX}/{passage}",
        })
    from backend.pipeline.chapter_preview_publish import catalog, chapter_entries
    root = Path(DATA_BASE_PATH)
    records = catalog(root)
    for units in records.values():
        for entry in units.values():
            passage = entry["chapter"]
            reference = parse_reference(passage)
            key = str(reference["slug"]).lower(), int(reference["chapter"])
            if pages.get(key, {}).get("kind") != "chapter":
                pages[key] = {"kind": "chapter", "passage": passage, "source": entry["source"],
                              "media": "audio", "title": ""}
    for page in pages.values():
        passage = page.get("passage")
        if not passage:
            continue
        entries = chapter_entries(passage, records)
        plan = root / "chapter_exposition" / passage / "listening-units.json"
        existing = plan.is_file()
        page["published_slides"] = bool(entries or existing)
        if entries:
            page["published_unit_count"] = len(entries)
            titles = [entry["title"] for _, _, entry in entries]
            page["unit_titles"] = titles
            if existing and page.get("title"):
                titles = [*titles, page["title"]]
            page["title"] = "、".join(titles)
    return pages


_NOTES_PASSAGE_CHAPTER_RE = re.compile(r"^(?:馬太福音|马太福音|太)\s*(\d+)(?:\s*[:：]|$)")
_NOTES_SLUG_CHAPTER_RE = re.compile(r"^notes-matthew-(\d+)(?:-|$)")


def notes_reading_decks() -> tuple[dict[tuple[str, int], list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Scan staged ``notes-*`` Visual Reading Decks, indexed by ``(book_slug, chapter)`` and ``project_id``."""
    from backend.api.config import DATA_BASE_PATH

    by_chapter: dict[tuple[str, int], list[dict[str, Any]]] = {}
    by_project: dict[str, dict[str, Any]] = {}
    root = Path(DATA_BASE_PATH) / "unit_argument_series"
    if not root.is_dir():
        return by_chapter, by_project
    for series_dir in sorted(root.iterdir()):
        if not series_dir.is_dir() or not series_dir.name.startswith("notes-"):
            continue
        deck_path = series_dir / "reading_deck" / "reading_deck.json"
        if not deck_path.is_file():
            continue
        try:
            deck = json.loads(deck_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        slides = deck.get("slides") or []
        if not slides:
            continue
        info: dict[str, Any] = {
            "series": series_dir.name,
            "href": f"/resources/wang-repository/reading-deck/{quote(series_dir.name, safe='')}?from=notes",
            "slide_count": len(slides),
            "title": str(deck.get("deck_title") or ""),
        }
        src_path = series_dir / "notes-source.json"
        if src_path.is_file():
            try:
                src = json.loads(src_path.read_text(encoding="utf-8"))
                pid = str(src.get("project_id") or "").strip()
                if pid:
                    by_project[pid] = info
            except (OSError, ValueError):
                pass
        passage = str(deck.get("passage") or "").strip()
        match = _NOTES_PASSAGE_CHAPTER_RE.match(passage)
        chap_num: int | None = int(match.group(1)) if match else None
        if chap_num is None:
            sm = _NOTES_SLUG_CHAPTER_RE.match(series_dir.name)
            if sm and int(sm.group(1)) > 0:
                chap_num = int(sm.group(1))
        if chap_num is not None and chap_num > 0:
            by_chapter.setdefault(("mat", chap_num), []).append(info)
    return by_chapter, by_project


def notes_pages() -> dict[tuple[str, int], dict[str, Any]]:
    """教授釋經筆記有按章页面的章（AI 朗读，`notes_chapters.json` ＋ 圖文精讀簡報）。"""

    from backend.api.config import DATA_BASE_PATH
    from backend.pipeline import chapter_title, notes_chapter
    from backend.api.scripture import parse_reference

    decks_by_chapter, _ = notes_reading_decks()
    pages: dict[tuple[str, int], dict[str, Any]] = {}
    for chapter in notes_chapter.load_chapters(Path(DATA_BASE_PATH)).values():
        reference = parse_reference(chapter.passage)
        key = (str(reference["slug"]).lower(), int(reference["chapter"]))
        entry: dict[str, Any] = {
            "kind": "chapter",
            "source": NOTES,
            "passage": chapter.passage,
            # 跟讲道的按章页面一样，书卷页这一行写这一章讲什么（负责人 2026-11-06）。
            "title": chapter_title.load(Path(DATA_BASE_PATH), chapter.passage, NOTES) or "",
            "media": "audio",
            "ai_voice": True,
        }
        if key in decks_by_chapter:
            entry["reading_deck"] = decks_by_chapter[key][0]
            entry["reading_decks"] = decks_by_chapter[key]
        pages[key] = entry
    for key, deck_list in decks_by_chapter.items():
        if key not in pages:
            pages[key] = {
                "kind": "chapter",
                "source": NOTES,
                "passage": f"{key[0]}-{key[1]}",
                "title": " · ".join(d["title"] for d in deck_list if d.get("title")),
                "reading_deck": deck_list[0],
                "reading_decks": deck_list,
            }
    return pages


def _matthew_navigation(materials: list[dict[str, Any]], chapters: list[dict[str, Any]]) -> dict[str, Any]:
    series = []
    related = []
    grouped = set()
    for key, source in (("nysc", "紐約靈命進深會"), ("notes", NOTES)):
        available = [row["chapter"] for row in chapters if any(s["name"] == source for s in row["sources"])]
        if available:
            series.append({"id": key, "source": source, "chapters": available})
            grouped.update(item["id"] for item in materials if item["source"] == source)

    def public_talk(item: dict[str, Any]) -> dict[str, Any]:
        return {key: item[key] for key in ("title", "href", "source", "scripture")}

    for key, series_id, source, output in (
        ("matthew-2007", "马太福音 24-28 释经", "其他教會（名稱未記錄）", series),
        ("dallas-matthew-24", "馬太福音24 章 釋經", "達拉斯聖道教會", related),
    ):
        members = [
            item for item in materials if item["kind"] == "sermon" and (
                item["series_id"] == series_id  # A recorded series remains intact across catalog chapters.
                or (key == "dallas-matthew-24" and item["id"] == "S 200531")
            ) and item["source"] == source
        ]
        if members:
            members.sort(key=lambda item: (item["series_order"] or float("inf"), item["date"] or "", item["id"]))
            if key == "matthew-2007":
                published_chapters = sorted({
                    row["chapter"] for row in chapters
                    if any(p.get("source") == "Ruxin" and p.get("published_slides") for p in (row.get("pages") or []))
                })
                if published_chapters:
                    group = {"id": key, "source": "Ruxin", "chapters": published_chapters, "available": True}
                else:
                    group = {"id": key, "source": source, "items": [public_talk(item) for item in members], "available": False}
            else:
                group = {"id": key, "source": source, "items": [public_talk(item) for item in members]}
            output.append(group)
            grouped.update(item["id"] for item in members)
    talks = sorted(
        (item for item in materials if item["kind"] == "sermon" and item["id"] not in grouped
         and any(book == "mat" for book, _ in item["chapters"])),
        key=lambda item: (item["source"], item["title"]),
    )
    # Structural notes belong to their course topic even without a single chapter assignment.
    _, decks_by_project = notes_reading_decks()
    notes_overviews: dict[str, list[dict[str, Any]]] = {}
    for item in materials:
        if item["kind"] == "notes" and not item["chapters"]:
            href = str(item.get("href") or "")
            project_tail = href.rstrip("/").rsplit("/", 1)[-1] if href else ""
            deck_info = decks_by_project.get(project_tail) or decks_by_project.get(str(item.get("title") or ""))
            row_item: dict[str, Any] = {"title": item["title"], "href": href}
            if deck_info:
                row_item["reading_deck"] = deck_info
            notes_overviews.setdefault(item["lecture_title"], []).append(row_item)
    return {
        "series": series, "related": related, "talks": [public_talk(item) for item in talks],
        "notes_overviews": [
            {"title": title, "items": entries} for title, entries in notes_overviews.items()
        ],
    }


def chapter_pages_by_source() -> dict[tuple[str, int], list[dict[str, Any]]]:
    """每章支援多個講道來源的按章頁面（例如第 24、26 章同時有 NYSC 與 Ruxin）。"""
    from backend.api.config import DATA_BASE_PATH
    from backend.api.scripture import parse_reference
    from backend.pipeline.chapter_preview_publish import catalog, chapter_entries

    base = chapter_pages()
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = {
        key: [page] for key, page in base.items()
    }
    root = Path(DATA_BASE_PATH)
    records = catalog(root)
    seen_pairs: set[tuple[str, int, str]] = set()
    for units in records.values():
        for entry in units.values():
            passage = entry["chapter"]
            src = entry.get("source") or "紐約靈命進深會"
            reference = parse_reference(passage)
            key = str(reference["slug"]).lower(), int(reference["chapter"])
            triple = (key[0], key[1], src)
            if triple in seen_pairs:
                continue
            seen_pairs.add(triple)
            entries = chapter_entries(passage, records, source=src)
            if not entries:
                continue
            existing_list = grouped.setdefault(key, [])
            match = next((p for p in existing_list if p.get("source") == src), None)
            if match is None:
                match = {
                    "kind": "chapter",
                    "passage": passage,
                    "source": src,
                    "media": "audio",
                    "title": "、".join(e["title"] for _, _, e in entries),
                    "published_slides": True,
                    "published_unit_count": len(entries),
                }
                existing_list.append(match)
            else:
                plan = root / "chapter_exposition" / passage / "listening-units.json"
                has_plan = plan.is_file() and src == "紐約靈命進深會"
                titles = [e["title"] for _, _, e in entries]
                if has_plan and match.get("title"):
                    # Keep legacy plan title if not already merged
                    pass
                match["published_slides"] = True
                match["published_unit_count"] = len(entries)
                match["title"] = "、".join(titles)
    return grouped


def book_chapters(materials: list[dict[str, Any]], slug: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
    """第二层：这卷书有讲道的章，各来源各几篇，有什么页面，有没有综合文章。"""

    pages_by_key = chapter_pages_by_source()
    notes = notes_pages()
    by_chapter: dict[int, list[dict[str, Any]]] = {}
    for item in materials:
        for book, chapter in item["chapters"]:
            if book == slug:
                by_chapter.setdefault(chapter, []).append(item)
    numbers = set(by_chapter) | {
        n for (b, n), plist in pages_by_key.items()
        if b == slug and any(p.get("published_unit_count") for p in plist)
    }
    if slug == "mat":
        numbers.update(number for book, number in notes if book == slug)
    rows = []
    for number in sorted(numbers):
        key = slug, number
        sources = _count(by_chapter.get(number, []))
        plist = pages_by_key.get(key) or []
        for page in plist:
            if page.get("published_unit_count") and not any(s["name"] == page["source"] for s in sources):
                sources.append({"name": page["source"], "count": 0, "unit": "講"})
        if key in notes and not any(source["name"] == NOTES for source in sources):
            sources.append({"name": NOTES, "count": 0, "unit": "講"})
        all_pages = [
            {k: v for k, v in p.items() if k != "passages"}
            for p in [*plist, *([notes[key]] if key in notes else [])]
        ]
        rows.append({
            "chapter": number,
            "sources": sources,
            "page": {k: v for k, v in plist[0].items() if k != "passages"} if plist else None,
            "pages": all_pages,
            "articles": [] if slug == "mat" else [article for article in articles if key in article["chapters"]],
        })
    sources = _count(list({(i["kind"], i["id"]): i for rows in by_chapter.values() for i in rows}.values()))
    if slug == "mat" and any(book == slug for book, _ in notes) and not any(s["name"] == NOTES for s in sources):
        sources.append({"name": NOTES, "count": 0, "unit": "講"})
    result = {"slug": slug, "name": _NAME[slug], "sources": sources, "chapters": rows}
    if slug == "mat":
        result["navigation"] = _matthew_navigation(materials, rows)
    return result


def chapter(materials: list[dict[str, Any]], slug: str, number: int, articles: list[dict[str, Any]]) -> dict[str, Any]:
    """第三层：一章，按来源分开；有按章页面的来源给页面，其余列出讲道。"""

    plist = chapter_pages_by_source().get((slug, number)) or []
    pages_by_src = {p["source"]: p for p in plist}
    notes = notes_pages()
    here = [item for item in materials if (slug, number) in item["chapters"]]
    sources = []
    for entry in _count(here):
        listed = sorted(
            (item for item in here if item["source"] == entry["name"]),
            key=lambda item: (str(item["date"] or ""), item["title"]),
        )
        source = {
            **entry,
            "items": [{k: item[k] for k in ("kind", "id", "title", "date", "href")} for item in listed],
        }
        if entry["name"] in pages_by_src:
            source["page"] = pages_by_src[entry["name"]]
        elif entry["name"] == NOTES and (slug, number) in notes:
            source["page"] = notes[(slug, number)]
        sources.append(source)
    for page in plist:
        if page.get("published_unit_count") and not any(s["name"] == page["source"] for s in sources):
            sources.append({"name": page["source"], "count": 0, "unit": "講", "items": [], "page": page})
    if slug == "mat" and (slug, number) in notes and not any(source["name"] == NOTES for source in sources):
        sources.append({"name": NOTES, "count": 0, "unit": "講", "items": [], "page": notes[(slug, number)]})
    if not sources:
        raise HTTPException(status_code=404, detail="這一章還沒有講道。")
    return {
        "slug": slug,
        "name": _NAME[slug],
        "chapter": number,
        "sources": sources,
        "articles": [a for a in articles if (slug, number) in a["chapters"]],
    }


def _articles() -> list[dict[str, Any]]:
    """已发布的综合文章，各归它的经文所在的章（专题文章归每一处核心经文）。"""

    from backend.api.public_wang_articles import list_public_articles

    out = []
    for article in list_public_articles()["articles"]:
        references = article.get("core_scripture") if article.get("product_kind") == "theological_topic_essay" else None
        references = references or ([article["scripture"]] if article.get("scripture") else [])
        chapters = set()
        for reference in references:
            slug = _SLUG_OF_OSIS.get(str(reference.get("book") or ""))
            if slug:
                chapters.add((slug, int(reference.get("chapter") or 0)))
        out.append({"title": article["title"], "href": article["href"], "chapters": chapters})
    return out


def _public(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"title": a["title"], "href": a["href"]} for a in articles]


def _materials() -> list[dict[str, Any]]:
    from backend.api.config import WANG_MATTHEW_SOURCE_COVERAGE_FILE, WANG_SERMON_CATALOG_FILE

    return items(_read(WANG_SERMON_CATALOG_FILE), _read(WANG_MATTHEW_SOURCE_COVERAGE_FILE))


def _book(slug: str) -> str:
    slug = slug.lower()
    if slug not in _NAME:
        raise HTTPException(status_code=404, detail="沒有這卷書。")
    return slug


# Books with known exposition series in the current reader catalog.
_READER_EXPOSITION_BOOKS = ("mat", "jhn", "rom", "1co", "2co", "1ti", "2ti", "tit")


def has_current_reader_slides(data_root: Path, passage: str) -> bool:
    """Check the same released plan and source-bound slides used by the listener."""
    from backend.pipeline import chapter_listening_catalog, chapter_listening_units, chapter_unit_publish

    from backend.pipeline.chapter_preview_publish import catalog, chapter_entries
    if chapter_entries(passage, catalog(data_root)):
        return True
    path = chapter_unit_publish.path_for(data_root, passage)
    try:
        plan = _read(path)
        if plan.get("status") != "published" or plan.get("catalog_mode") != "units_only":
            return False
        if not all(entry.get("changeset") for entry in plan["inputs"]):
            return False
        reviewed_units = {key for key, unit in plan["units"].items() if unit.get("reviewed_slide_bundle")}
        reviewed_subunits = {
            (key, sub["id"])
            for key, unit in plan["units"].items()
            for sub in unit["sub_units"]
            if sub.get("reviewed_slide_bundle")
        }
        if not (reviewed_units or reviewed_subunits) or not chapter_unit_publish.load_summary(data_root, passage):
            return False
        index = chapter_listening_units.build(data_root, passage, plan=plan)
        for section in index["sections"]:
            parent = chapter_listening_catalog.parent_passage(section)
            if parent not in reviewed_units and (parent, section.get("sub_unit_id")) not in reviewed_subunits:
                continue
            if any(recording.get("media_url") and recording.get("seconds", 0) > 0 and recording.get("slides")
                   for recording in section["sermons"]):
                return True
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return False


def reader_exposition_books(data_root: Path) -> list[dict[str, Any]]:
    from backend.pipeline.chapter_material import CHAPTERS
    from backend.pipeline.chapter_preview_publish import catalog

    ready: set[str] = set()
    for units in catalog(data_root).values():
        for entry in units.values():
            slug = str(entry.get("chapter") or "").split("-", 1)[0]
            if slug in _READER_EXPOSITION_BOOKS:
                ready.add(slug)
    for passage in reversed(tuple(CHAPTERS)):
        slug = passage.split("-", 1)[0]
        if slug in _READER_EXPOSITION_BOOKS and slug not in ready and has_current_reader_slides(data_root, passage):
            ready.add(slug)
    return [
        {"slug": slug, "name": _NAME[slug], "available": slug in ready}
        for slug in _READER_EXPOSITION_BOOKS
    ]


@router.get("/books")
def get_books() -> dict[str, Any]:
    from backend.api.config import DATA_BASE_PATH

    return {**books(_materials()), "exposition_books": reader_exposition_books(Path(DATA_BASE_PATH))}


@router.get("/books/{slug}")
def get_book(slug: str) -> dict[str, Any]:
    slug = _book(slug)
    result = book_chapters(_materials(), slug, [] if slug == "mat" else _articles())
    if not result["chapters"]:
        raise HTTPException(status_code=404, detail="這卷書還沒有講道。")
    for row in result["chapters"]:
        row["articles"] = _public(row["articles"])
    return result


@router.get("/books/{slug}/{number}")
def get_chapter(slug: str, number: int) -> dict[str, Any]:
    result = chapter(_materials(), _book(slug), number, _articles())
    result["articles"] = _public(result["articles"])
    return result


_READING_DECK_SERIES_RE = re.compile(r"^[A-Za-z0-9_-]+$")


@router.get("/reading-decks/{series}")
def get_reading_deck(series: str) -> dict[str, Any]:
    from backend.api.config import DATA_BASE_PATH
    from backend.pipeline.notes_reading_deck_renderer import build_reading_deck_api_payload

    if not _READING_DECK_SERIES_RE.fullmatch(series):
        raise HTTPException(status_code=404, detail="找不到這份圖文精讀。")
    series_dir = Path(DATA_BASE_PATH) / "unit_argument_series" / series
    if not (series_dir / "reading_deck" / "reading_deck.json").is_file():
        raise HTTPException(status_code=404, detail="找不到這份圖文精讀。")
    return build_reading_deck_api_payload(series_dir)


@router.get("/reading-decks/{series}/pptx")
def download_reading_deck_pptx(series: str) -> Response:
    from backend.api.config import DATA_BASE_PATH
    from backend.pipeline.notes_reading_deck_pptx import build_reading_deck_pptx_bytes
    from backend.pipeline.notes_reading_deck_renderer import build_reading_deck_api_payload

    if not _READING_DECK_SERIES_RE.fullmatch(series):
        raise HTTPException(status_code=404, detail="找不到這份圖文精讀。")
    series_dir = Path(DATA_BASE_PATH) / "unit_argument_series" / series
    if not (series_dir / "reading_deck" / "reading_deck.json").is_file():
        raise HTTPException(status_code=404, detail="找不到這份圖文精讀。")
    payload = build_reading_deck_api_payload(series_dir)
    pptx_bytes = build_reading_deck_pptx_bytes(payload)
    safe_title = re.sub(r'[\\/:*?"<>|\s]+', "_", str(payload.get("deck_title") or series)).strip("_") or series
    utf8_name = quote(f"{safe_title}.pptx", safe="")
    ascii_name = f"{series}.pptx"
    return Response(
        content=pptx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={
            "Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}',
            "Cache-Control": "no-store",
        },
    )
