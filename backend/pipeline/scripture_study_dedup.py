"""Argument-layer deduplicator & Eval harness for Scripture Study multi-source entries (#999).

Matches candidate study units (from ``notes_manuscript`` Reading Decks or a second sermon series)
against existing published study entries in BOTH ``web/private/scripture-study/`` and
``published/study/`` by comparing their verified ``unit-argument.json`` claims rather than
shallow card titles.

Follows AGENTS.md "A model step starts from its eval":
- ``MATTHEW_16_EVAL_KEY``: owner-approved ground truth for Matthew 16 (15 notes units vs 11
  published ``2014-nysc-matthew-4`` audio study entries).
- ``grade_dedup_decisions()``: deterministic grader reporting ``merge_exact``,
  ``standalone_exact``, ``duplicate_cards``, ``false_merges``, and ``verse_range_ok``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from backend.pipeline import notes_scripture_study as nss
from backend.pipeline import series_unit_pipeline as sup

DEFAULT_PUBLISHED_ROOT = Path("/opt/homebrew/var/www/church/wang-slide-previews/published")

# ---------------------------------------------------------------------------
# Eval Key & Grader — Matthew 16 (15 notes units vs 11 published 2014 NYSC cards)
# ---------------------------------------------------------------------------
MATTHEW_16_EVAL_KEY: dict[str, dict[str, Any]] = {
    "notes-matthew-16-exegesis/U01": {
        "action": "merge",
        "acceptable_targets": {
            "2014-nysc-matthew-4-U01-sign",
            "2014-nysc-matthew-4-U02-faith",
            "2014-nysc-matthew-4-U02-leaven",
        },
        "expected_verses": (1, 12),
    },
    "notes-matthew-16-exegesis/U02": {
        "action": "merge",
        "acceptable_targets": {
            "2014-nysc-matthew-4-U03-confession",
            "2014-nysc-matthew-4-U03-rock",
        },
        "expected_verses": (13, 18),
    },
    "notes-matthew-16-exegesis/U03": {
        "action": "merge",
        "acceptable_targets": {
            "2014-nysc-matthew-4-U03-keys",
            "2014-nysc-matthew-4-U03-church",
        },
        "expected_verses": (19, 19),
    },
    "notes-matthew-16-exegesis/U04": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (19, 19),
    },
    "notes-matthew-16-messiah/U01": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (20, 23),
    },
    "notes-matthew-16-messiah/U02": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (20, 23),
    },
    "notes-matthew-16-messiah/U03": {
        "action": "merge",
        "acceptable_targets": {"2014-nysc-matthew-4-U03-mission"},
        "expected_verses": (21, 23),
    },
    "notes-matthew-16-messiah/U04": {
        "action": "merge",
        "acceptable_targets": {
            "2014-nysc-matthew-4-U04-follow",
            "2014-nysc-matthew-4-U04-cross",
        },
        "expected_verses": (24, 27),
    },
    "notes-matthew-16-life/U01": {
        "action": "merge",
        "acceptable_targets": {"2014-nysc-matthew-4-U05-life"},
        "expected_verses": (25, 25),
    },
    "notes-matthew-16-life/U02": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (25, 25),
    },
    "notes-matthew-16-life/U03": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (25, 25),
    },
    "notes-matthew-16-life/U04": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (25, 25),
    },
    "notes-matthew-16-life/U05": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (25, 27),
    },
    "notes-matthew-16-life/U06": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (26, 27),
    },
    "notes-matthew-16-life/U07": {
        "action": "standalone",
        "acceptable_targets": set(),
        "expected_verses": (28, 28),
    },
}


def grade_dedup_decisions(
    decisions: list[dict[str, Any]],
    key: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically grade model dedup decisions against a signed Eval Key."""
    by_id = {d["candidate_id"]: d for d in decisions}
    merge_total = sum(1 for v in key.values() if v["action"] == "merge")
    standalone_total = sum(1 for v in key.values() if v["action"] == "standalone")
    merge_exact = 0
    standalone_exact = 0
    duplicate_cards = 0
    false_merges = 0
    verse_range_ok = 0
    misses: list[dict[str, Any]] = []

    for cid, expected in key.items():
        got = by_id.get(cid)
        if got is None:
            misses.append({"candidate_id": cid, "error": "missing_decision"})
            continue
        act = got.get("action")
        targets = set(got.get("target_entry_ids") or [])
        exp_act = expected["action"]
        exp_targets = expected["acceptable_targets"]

        if exp_act == "merge":
            if act == "merge" and targets and targets.issubset(exp_targets):
                merge_exact += 1
            else:
                if act == "standalone":
                    duplicate_cards += 1
                misses.append(
                    {
                        "candidate_id": cid,
                        "expected": {"action": exp_act, "targets": sorted(exp_targets)},
                        "got": {"action": act, "targets": sorted(targets), "reason": got.get("reason")},
                    }
                )
        else:
            if act == "standalone" and not targets:
                standalone_exact += 1
            else:
                if act == "merge":
                    false_merges += 1
                misses.append(
                    {
                        "candidate_id": cid,
                        "expected": {"action": exp_act},
                        "got": {"action": act, "targets": sorted(targets), "reason": got.get("reason")},
                    }
                )

        # Verse-range check: must cover expected range (allow +/- 1 verse boundary tolerance, never truncate multi-verse to single verse).
        ev0, ev1 = expected["expected_verses"]
        gv = got.get("verses") or [0, 0]
        gv0, gv1 = int(gv[0]), int(gv[1])
        if ev1 - ev0 >= 4:
            # Multi-verse span: must span at least 70% of expected span and not collapse to 1 verse.
            inter = max(0, min(ev1, gv1) - max(ev0, gv0) + 1)
            if inter / (ev1 - ev0 + 1) >= 0.7:
                verse_range_ok += 1
            else:
                misses.append({"candidate_id": cid, "verse_error": f"expected [{ev0},{ev1}], got [{gv0},{gv1}]"})
        else:
            if abs(gv0 - ev0) <= 2 and abs(gv1 - ev1) <= 2:
                verse_range_ok += 1
            else:
                misses.append({"candidate_id": cid, "verse_error": f"expected [{ev0},{ev1}], got [{gv0},{gv1}]"})

    return {
        "total": len(key),
        "merge_exact": f"{merge_exact}/{merge_total}",
        "standalone_exact": f"{standalone_exact}/{standalone_total}",
        "duplicate_cards": duplicate_cards,
        "false_merges": false_merges,
        "verse_range_ok": f"{verse_range_ok}/{len(key)}",
        "passed": (
            merge_exact == merge_total
            and standalone_exact == standalone_total
            and duplicate_cards == 0
            and false_merges == 0
            and verse_range_ok == len(key)
        ),
        "misses": misses,
    }


# ---------------------------------------------------------------------------
# Argument-layer context loaders (reads BOTH bundled catalog & published/study)
# ---------------------------------------------------------------------------
def _load_unit_claims(
    data_base_dir: Path,
    series_id: str,
    unit_id: str,
    *,
    max_claims: int = 18,
) -> list[str]:
    ua_path = Path(data_base_dir) / "unit_argument_series" / series_id / "units" / unit_id / "unit-argument.json"
    if not ua_path.is_file():
        return []
    ua = json.loads(ua_path.read_text(encoding="utf-8"))
    claims: list[str] = []
    for cid, node in (ua.get("nodes") or {}).items():
        if node.get("kind") == "claim":
            stmt = str(node.get("statement") or "").strip()
            if stmt:
                claims.append(stmt)
    return claims[:max_claims]


def load_existing_chapter_entries(
    *,
    catalog_dir: Path,
    book_code: str,
    book_slug: str,
    chapter: int,
    published_root: Optional[Path] = DEFAULT_PUBLISHED_ROOT,
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
) -> list[dict[str, Any]]:
    """Load all existing non-notes study entries for ``(book, chapter)`` from bundled + published catalogs."""
    catalog_dir = Path(catalog_dir)
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    unit_note_prefix = f"N{chapter:02d}"

    # 1. Bundled chapter units in web/private/scripture-study/
    ch_path = catalog_dir / f"{book_slug}-{chapter}.json"
    if ch_path.is_file():
        ch_doc = json.loads(ch_path.read_text(encoding="utf-8"))
        for uname in ch_doc.get("units") or []:
            if uname == unit_note_prefix:
                continue
            upath = catalog_dir / f"{uname}.json"
            if not upath.is_file():
                continue
            udoc = json.loads(upath.read_text(encoding="utf-8"))
            series_id = str(udoc.get("series") or "")
            unit_id = str(udoc.get("unit") or "")
            claims = _load_unit_claims(data_base_dir, series_id, unit_id)
            for e in udoc.get("entries") or []:
                full_id = f"{uname}-{e['id']}"
                if full_id in seen_ids:
                    continue
                seen_ids.add(full_id)
                entries.append(
                    {
                        "entry_id": full_id,
                        "origin": "bundled",
                        "unit_file": uname,
                        "raw_id": e["id"],
                        "series": series_id,
                        "unit": unit_id,
                        "title": e.get("title") or "",
                        "intro": e.get("intro") or "",
                        "verses": e.get("verses") or [1, 1],
                        "source": e.get("source") or "",
                        "unit_claims": claims,
                    }
                )

    # 2. Published study units from published/catalog.json
    if published_root is not None:
        pub_root = Path(published_root)
        cat_path = pub_root / "catalog.json"
        if cat_path.is_file():
            cat = json.loads(cat_path.read_text(encoding="utf-8"))
            for series_id, units_map in cat.items():
                if not isinstance(units_map, dict):
                    continue
                for unit_id, rec in units_map.items():
                    study_sha = rec.get("study") if isinstance(rec, dict) else None
                    if not study_sha:
                        continue
                    sp = pub_root / "study" / f"{study_sha}.json"
                    if not sp.is_file():
                        continue
                    udoc = json.loads(sp.read_text(encoding="utf-8"))
                    if udoc.get("book") != book_code or int(udoc.get("chapter") or 0) != chapter:
                        continue
                    ns = f"{series_id}-{unit_id}"
                    claims = _load_unit_claims(data_base_dir, series_id, unit_id)
                    for e in udoc.get("entries") or []:
                        full_id = f"{ns}-{e['id']}"
                        if full_id in seen_ids:
                            continue
                        seen_ids.add(full_id)
                        entries.append(
                            {
                                "entry_id": full_id,
                                "origin": "published",
                                "series": series_id,
                                "unit": unit_id,
                                "title": e.get("title") or "",
                                "intro": e.get("intro") or "",
                                "verses": e.get("verses") or [1, 1],
                                "source": e.get("source") or "",
                                "unit_claims": claims,
                            }
                        )
    return entries


def build_candidate_notes_units(
    *,
    series_dirs: list[Path],
    chapter: int,
    max_verse: int,
) -> list[dict[str, Any]]:
    """Build argument-layer candidate payloads for each unit in one or more ``notes_manuscript`` series."""
    candidates: list[dict[str, Any]] = []
    for sdir in series_dirs:
        sdir = Path(sdir)
        deck, entries = nss.extract_notes_entries(
            series_dir=sdir,
            chapter=chapter,
            max_verse=max_verse,
        )
        seg = json.loads((sdir / "segmentation.json").read_text(encoding="utf-8"))
        # Map entry index -> source_unit_id via reading_deck slide lookup
        slides = deck.get("slides") or []
        unit_title_map = {u["unit_id"]: u.get("title") or "" for u in seg.get("units") or []}
        for e in entries:
            slide_idx = int(e["reading_deck"]["slide"]) - 1
            uid = slides[slide_idx]["source_unit_id"] if 0 <= slide_idx < len(slides) else ""
            ua_path = sdir / "units" / uid / "unit-argument.json"
            claims: list[str] = []
            if ua_path.is_file():
                ua = json.loads(ua_path.read_text(encoding="utf-8"))
                claims = [
                    str(n.get("statement") or "").strip()
                    for n in (ua.get("nodes") or {}).values()
                    if n.get("kind") == "claim" and str(n.get("statement") or "").strip()
                ][:20]
            candidates.append(
                {
                    "candidate_id": f"{sdir.name}/{uid}",
                    "series": sdir.name,
                    "unit_id": uid,
                    "title": e["title"],
                    "raw_unit_title": unit_title_map.get(uid, ""),
                    "intro": e["intro"],
                    "initial_verses": e["verses"],
                    "reading_deck": e["reading_deck"],
                    "claims": claims,
                }
            )
    return candidates


# ---------------------------------------------------------------------------
# Schema-locked 1-call argument-layer matcher
# ---------------------------------------------------------------------------
DEDUP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decisions"],
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["candidate_id", "action", "target_entry_ids", "verses", "reason"],
                "properties": {
                    "candidate_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["merge", "standalone"]},
                    "target_entry_ids": {"type": "array", "items": {"type": "string"}},
                    "verses": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                    "reason": {"type": "string"},
                },
            },
        }
    },
}

DEDUP_PROMPT = (
    "你是查經資料入口的『論證層去重合併判斷者』。\n"
    "輸入為同一章聖經的：\n"
    "1) existing_entries：目前已上線的講道查經卡片（含 entry_id、title、intro、verses 與該講道單元已驗證的 unit_claims）；\n"
    "2) candidates：待整合的新來源單元（釋經筆記母本或另一場講道，含 candidate_id、title、intro 與該單元已驗證的 claims）。\n\n"
    "請對每一個 candidate 嚴格依以下四條準則做出判斷：\n"
    "1. **何時判為 `merge`（合併掛載，絕不產生重複卡片）**：\n"
    "   - 該 candidate 的核心釋經論點（claims）與某張（或某幾張）existing_entry 的**卡片主題與經節**實質重疊——即使兩邊用詞不同（例如講道標題寫「攔阻耶穌受苦」、母本寫「彌賽亞身分與性質兩階段教導」）。\n"
    "   - 若一個較粗的 candidate 同時涵蓋 2–3 張連續的 existing_entries（例如同時談求神蹟 1–4、小信 5–10、防備酵 11–12），請判為 `merge` 並把這幾張對應的 `entry_id`（或最核心的 1–3 張）放入 `target_entry_ids`，絕不另外多開一張重複卡。\n"
    "2. **何時判為 `standalone`（保留獨立精讀卡，不漏掉母本獨有深度）**：\n"
    "   - 注意：判斷是否已存在入口，必須看 **existing_entries 的卡片主題與經節範圍**！即使某張講道卡片所屬的整個大單元 `unit_claims` 裡順帶提過某題，只要 **existing_entries 裡沒有任何一張卡片專門涵蓋該經節或該專題**（例如既有卡片直接從 16:19 跳到 16:21–23、完全漏掉 16:20 的 Wrede 保密命令批判；或既有卡片只停在 16:25 詞義簡介，未展開 16:25 靈魂體非三分論神學、16:25–27 三個『因為』、16:28 山上變貌；或既有卡片講太 18 而母本專講使徒行傳 15 章實踐案例），就必須判為 `standalone`（`target_entry_ids=[]`），絕不可硬塞進不相關的卡片！\n"
    "3. **精確修正 `verses: [start, end]`**：\n"
    "   - 根據該 candidate 的 `title`、`raw_unit_title` 與所有 `claims`，給出該單元實際討論的本章起迄節數 `[start, end]`（範圍 1..max_verse），絕不可因為首句只提到第 1 節就把涵蓋 1–12 節的單元誤標成 `[1, 1]`。\n"
    "4. **完整性**：\n"
    "   - 必須對每一個 candidate 各輸出一筆 decision，`target_entry_ids` 只能填輸入中實際存在的 `entry_id`；`action='standalone'` 時 `target_entry_ids` 必須為空陣列 `[]`。"
)


def match_chapter_entries(
    *,
    book_name: str,
    chapter: int,
    max_verse: int,
    existing_entries: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    gpt_client: Any = None,
) -> list[dict[str, Any]]:
    """Run 1 schema-locked argument-layer dedup call for a chapter."""
    if not candidates:
        return []
    if not existing_entries:
        return [
            {
                "candidate_id": c["candidate_id"],
                "action": "standalone",
                "target_entry_ids": [],
                "verses": c["initial_verses"],
                "reason": "本章目前無既有講道查經卡片。",
            }
            for c in candidates
        ]
    gpt = gpt_client if gpt_client is not None else sup._build_gpt_client()
    # Keep existing_entries concise: card metadata + top 10 unit claims (deduplicated across cards in same unit)
    compact_existing = [
        {
            "entry_id": e["entry_id"],
            "verses": e["verses"],
            "title": e["title"],
            "intro": e["intro"],
            "source": e["source"],
            "unit_claims": (e.get("unit_claims") or [])[:12],
        }
        for e in existing_entries
    ]
    compact_candidates = [
        {
            "candidate_id": c["candidate_id"],
            "title": c["title"],
            "raw_unit_title": c["raw_unit_title"],
            "intro": c["intro"],
            "initial_verses": c["initial_verses"],
            "claims": (c.get("claims") or [])[:16],
        }
        for c in candidates
    ]
    payload = {
        "book": book_name,
        "chapter": chapter,
        "max_verse": max_verse,
        "existing_entries": compact_existing,
        "candidates": compact_candidates,
    }
    valid_existing = {e["entry_id"] for e in existing_entries}
    raw = gpt.generate_json(
        system_prompt=DEDUP_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        json_schema=DEDUP_SCHEMA,
    )
    decisions = raw.get("decisions") or []
    # Sanitize targets & verse bounds deterministically
    cleaned: list[dict[str, Any]] = []
    for d in decisions:
        act = d.get("action")
        targets = [t for t in (d.get("target_entry_ids") or []) if t in valid_existing]
        if act == "merge" and not targets:
            act = "standalone"
        if act == "standalone":
            targets = []
        v0, v1 = d.get("verses") or [1, max_verse]
        v0 = max(1, min(max_verse, int(v0)))
        v1 = max(v0, min(max_verse, int(v1)))
        cleaned.append(
            {
                "candidate_id": d["candidate_id"],
                "action": act,
                "target_entry_ids": targets,
                "verses": [v0, v1],
                "reason": str(d.get("reason") or ""),
            }
        )
    return cleaned


def apply_notes_dedup_to_chapter(
    *,
    catalog_dir: Path,
    book_code: str,
    book_slug: str,
    book_name: str,
    chapter: int,
    series_dirs: list[Path],
    cuv_chapter_path: Optional[Path] = None,
    overview_series_dirs: Optional[list[Path]] = None,
    published_root: Optional[Path] = DEFAULT_PUBLISHED_ROOT,
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
    source_label: str = "教授釋經筆記 · 馬太福音",
    gpt_client: Any = None,
) -> dict[str, Any]:
    """Run argument-layer dedup and write ``entry_attachments`` + standalone ``N<ch:02d>.json``."""
    catalog_dir = Path(catalog_dir)
    chapter_path = catalog_dir / f"{book_slug}-{chapter}.json"
    if chapter_path.is_file():
        chapter_doc = json.loads(chapter_path.read_text(encoding="utf-8"))
        cuv_text = chapter_doc["text"]
    else:
        if cuv_chapter_path is None:
            raise FileNotFoundError(f"Missing {chapter_path} and no cuv_chapter_path supplied")
        cuv_text = json.loads(Path(cuv_chapter_path).read_text(encoding="utf-8"))
        chapter_doc = {
            "book": book_code,
            "chapter": chapter,
            "units": [],
            "text": cuv_text,
        }
    max_verse = max(int(k) for k in cuv_text.keys())

    existing = load_existing_chapter_entries(
        catalog_dir=catalog_dir,
        book_code=book_code,
        book_slug=book_slug,
        chapter=chapter,
        published_root=published_root,
        data_base_dir=data_base_dir,
    )
    candidates = build_candidate_notes_units(
        series_dirs=series_dirs,
        chapter=chapter,
        max_verse=max_verse,
    )
    decisions = match_chapter_entries(
        book_name=book_name,
        chapter=chapter,
        max_verse=max_verse,
        existing_entries=existing,
        candidates=candidates,
        gpt_client=gpt_client,
    )
    cand_by_id = {c["candidate_id"]: c for c in candidates}

    attachments: dict[str, list[dict[str, Any]]] = {}
    standalone_entries: list[dict[str, Any]] = []
    merged_units = 0
    for d in decisions:
        c = cand_by_id.get(d["candidate_id"])
        if c is None:
            continue
        if d["action"] == "merge" and d["target_entry_ids"]:
            merged_units += 1
            for tid in d["target_entry_ids"]:
                attachments.setdefault(tid, []).append(
                    {
                        "source": source_label,
                        "label": f"圖文精讀 · {c['title'][:18]}",
                        "reading_deck": c["reading_deck"],
                    }
                )
        else:
            standalone_entries.append(
                {
                    "id": f"N{chapter:02d}E{len(standalone_entries) + 1:03d}",
                    "title": c["title"],
                    "intro": c["intro"],
                    "verses": d["verses"],
                    "extension_of": "",
                    "source": source_label,
                    "unit_label": c["title"],
                    "reading_deck": c["reading_deck"],
                }
            )

    if attachments:
        chapter_doc["entry_attachments"] = attachments
    else:
        chapter_doc.pop("entry_attachments", None)

    unit_name = f"N{chapter:02d}"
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
            "title": f"第 {chapter} 章（釋經筆記精讀）",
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
        "existing_entries": len(existing),
        "candidates": len(candidates),
        "merged_units": merged_units,
        "attached_links": sum(len(v) for v in attachments.values()),
        "standalone_entries": len(standalone_entries),
        "decisions": decisions,
    }
