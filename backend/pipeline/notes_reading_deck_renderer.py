"""Argument-driven Visual Reading Deck renderer for exegesis notes manuscripts (``notes_manuscript``) (#999).

Transforms a verified ``unit_argument_series/<series_id>`` (``notes_manuscript``) into an illustrated,
PPT-grade interactive Reading Deck (HTML + printable PDF) without requiring audio:
  1. Deterministic graph analysis (``build_notes_argument_brief``): loads ``notes-source.json``,
     ``segmentation.json``, and each unit's verified ``unit-argument.json``, extracting hub claims,
     supporting subtrees, refuted positions, embedded SVGs, and verbatim ``final.md`` excerpts.
  2. Structured deck generation (``generate_notes_reading_deck``): generates a schema-locked
     ``reading_deck.json`` (no raw HTML; every slide bound to exact ``source_unit_id`` and
     ``source_node_ids``).
  3. Deterministic validation (``validate_notes_reading_deck``): verifies 100% valid node refs,
     claim coverage, and zero third-person meta-commentary.
  4. Deterministic interactive HTML + Headless Chrome PDF rendering (``render_notes_reading_deck_html``,
     ``render_html_to_pdf``): includes keyboard slide navigation, overview mode, rich comparison
     tables/cards/flow diagrams, and a 1-click verbatim ``final.md`` traceability drawer per slide.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

from backend.pipeline import handout_lecture_renderer as hlr
from backend.pipeline import series_unit_pipeline as sup
from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write

SCHEMA_VERSION = "notes_reading_deck_v1"

SLIDE_LAYOUTS = [
    "comparison_table",
    "table_callout",
    "two_column",
    "three_cards",
    "four_stage_flow",
    "word_study_split",
]

READING_DECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["deck_title", "subtitle", "passage", "slides"],
    "properties": {
        "deck_title": {"type": "string"},
        "subtitle": {"type": "string"},
        "passage": {"type": "string"},
        "slides": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "slide_id",
                    "source_unit_id",
                    "source_node_ids",
                    "tag",
                    "title",
                    "banner",
                    "layout",
                    "table_headers",
                    "table_rows",
                    "columns",
                    "cards",
                    "stages",
                    "callout",
                    "reading_notes",
                ],
                "properties": {
                    "slide_id": {"type": "string"},
                    "source_unit_id": {"type": "string"},
                    "source_node_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    },
                    "tag": {"type": "string"},
                    "title": {"type": "string"},
                    "banner": {"type": "string"},
                    "layout": {"type": "string", "enum": SLIDE_LAYOUTS},
                    "table_headers": {"type": "array", "items": {"type": "string"}},
                    "table_rows": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["heading", "bullets", "highlight", "footnote"],
                            "properties": {
                                "heading": {"type": "string"},
                                "bullets": {"type": "array", "items": {"type": "string"}},
                                "highlight": {"type": "boolean"},
                                "footnote": {"type": "string"},
                            },
                        },
                    },
                    "cards": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["heading", "body"],
                            "properties": {
                                "heading": {"type": "string"},
                                "body": {"type": "string"},
                            },
                        },
                    },
                    "stages": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["label", "lines", "accent"],
                            "properties": {
                                "label": {"type": "string"},
                                "lines": {"type": "array", "items": {"type": "string"}},
                                "accent": {"type": "boolean"},
                            },
                        },
                    },
                    "callout": {"type": "string"},
                    "reading_notes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    },
                },
            },
        },
    },
}

DECK_GENERATION_PROMPT = (
    "你是《王守仁教授聖經講論文庫》的釋經圖文簡報設計專家。輸入是一章已通過忠實度審查的釋經筆記論證簡報（含各單元 U01..Unn 的論點、證據、原文詞彙、反駁立場與論證邊）。\n"
    "讀者將以『無音檔圖文精讀簡報』的方式直接翻頁閱讀——這也是讀者打開馬太福音的第一印象，必須**圖文並茂、視覺清晰、重點突出、絕不枯燥**。\n"
    "請嚴格遵守以下六條規則：\n"
    "1. **視覺多樣化（禁止整份千篇一律）**：依每個單元的論證形態挑選最適合的 layout：\n"
    "   - 平行經文／結構對應／詞義對比 → 用 `comparison_table` 或 `table_callout`（例如太 1:1–4:16 vs 創世記四段結構、`הָעַלְמָה` vs `παρθένος`）；\n"
    "   - 三個並列例證／三個稱謂／三個要點 → 用 `three_cards`（例如族譜跳代三個例證）；\n"
    "   - 原文字詞／數字奧秘／雙重角度 → 用 `word_study_split`（用 `banner` 醒目展示原文詞彙或公式，如 `דוד = ד(4) + ו(6) + ד(4) = 14`，搭配 `columns` 兩欄解析）；\n"
    "   - 敘事推進／預言應驗脈絡 → 用 `four_stage_flow`（3–4 個有序步驟卡片，重點步驟 `accent: true`）；\n"
    "   - 正反對照／釋經與神學呼應 → 用 `two_column`（核心欄 `highlight: true`）。\n"
    "2. **每頁一核心、簡潔高密度**：整章安排 10–14 張精煉投影片（每個單元 1–2 張，複雜長單元如 U03、U06、U07 可拆 2 張），讓所有釋經與神學核心主張（claims）完整覆蓋；"
    "每張投影片的 bullets／cards／table cells 要精煉可掃讀，絕不把大段散文整段塞進投影片格子裡。\n"
    "3. **嚴格聚焦釋經與神學意義**：保留希臘文／希伯來文原文詞彙、經文章節出處與關鍵推論前提；`生活應用` 故事細節與無關掌故不單獨佔頁。\n"
    "4. **100% 精準溯源**：每張投影片的 `source_unit_id` 與 `source_node_ids` 必須嚴格取自輸入簡報裡真實存在的 `unit_id` 與 `node_id`（不得捏造或留空）。\n"
    "5. **嚴格零腦補與清爽導讀語氣**：投影片文字與 `reading_notes`（每頁 1–2 段簡明精讀導言）必須 100% 忠於輸入論證圖，不得加入外部神學知識；"
    "嚴禁使用「證明作者」「作者在此論證」「作者試圖證明」等生硬第三方評述語氣，改用自然清楚的釋經導讀語氣。\n"
    "6. **未使用欄位填空陣列／空字串**：不屬於所選 layout 的欄位填 `[]` 或 `\"\"`，`callout` 放本頁最核心一句話結論。"
)


def build_notes_argument_brief(series_dir: Path) -> dict[str, Any]:
    """Deterministically build a compact, traceable argument brief from a staged notes series."""
    series_dir = Path(series_dir)
    source_pkg = json.loads((series_dir / "notes-source.json").read_text(encoding="utf-8"))
    seg = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))

    units_brief: list[dict[str, Any]] = []
    valid_nodes_by_unit: dict[str, set[str]] = {}
    core_claims_by_unit: dict[str, set[str]] = {}
    node_excerpts_by_unit: dict[str, dict[str, list[dict[str, Any]]]] = {}

    for u in seg.get("units") or []:
        uid = u["unit_id"]
        arg_path = series_dir / "units" / uid / "unit-argument.json"
        if not arg_path.exists():
            continue
        cand = json.loads(arg_path.read_text(encoding="utf-8"))
        nodes: dict[str, dict[str, Any]] = cand.get("nodes") or {}
        edges: list[dict[str, Any]] = cand.get("edges") or []
        sentences: list[dict[str, Any]] = cand.get("sentences") or []

        in_deg: Counter[str] = Counter()
        incoming: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in edges:
            in_deg[e["to_id"]] += 1
            incoming[e["to_id"]].append(
                {"from_id": e["from_id"], "relation": e["relation"], "reason": e.get("reason", "")}
            )

        valid_nodes_by_unit[uid] = set(nodes.keys())
        core_claims_by_unit[uid] = {
            nid
            for nid, nd in nodes.items()
            if nd.get("kind") == "claim" and nd.get("section_category") in ("釋經", "神學意義")
        }

        # Build verbatim source excerpt map per node (grouped by block_id)
        excerpts_map: dict[str, list[dict[str, Any]]] = {}
        para_text: dict[str, str] = {}
        para_meta: dict[str, dict[str, Any]] = {}
        for s in sentences:
            pid = s["paragraph"]
            para_text[pid] = para_text.get(pid, "") + s["text"]
            if pid not in para_meta:
                para_meta[pid] = {
                    "block_id": pid,
                    "block_kind": s.get("block_kind", "prose"),
                    "section_category": s.get("section_category", "釋經"),
                    "heading_path": s.get("heading_path") or [],
                }
        for nid, nd in nodes.items():
            seen_b: list[str] = []
            for pos in nd.get("at") or []:
                if 1 <= pos <= len(sentences):
                    bid = sentences[pos - 1]["paragraph"]
                    if bid not in seen_b:
                        seen_b.append(bid)
            excerpts_map[nid] = [
                {**para_meta[bid], "text": para_text[bid]}
                for bid in seen_b
                if bid in para_text
            ]
        node_excerpts_by_unit[uid] = excerpts_map

        # Hub claims (sorted by in-degree desc)
        hub_claims = [
            {
                "id": nid,
                "in_degree": in_deg[nid],
                "section_category": nd.get("section_category", "釋經"),
                "statement": nd["statement"],
            }
            for nid, nd in sorted(
                ((k, v) for k, v in nodes.items() if v.get("kind") == "claim"),
                key=lambda kv: (-in_deg[kv[0]], kv[0]),
            )
            if in_deg[nid] >= 2
        ][:6]

        compact_nodes = [
            {
                "id": nid,
                "kind": nd["kind"],
                "section_category": nd.get("section_category", "釋經"),
                "statement": nd["statement"],
                "in_degree": in_deg[nid],
                **({"incoming": incoming[nid]} if incoming[nid] else {}),
            }
            for nid, nd in nodes.items()
        ]

        units_brief.append(
            {
                "unit_id": uid,
                "title": u["title"],
                "passage": u.get("passage") or source_pkg.get("bible_verse") or "",
                "categories": u.get("categories") or [],
                "hub_claims": hub_claims,
                "nodes": compact_nodes,
            }
        )

    return {
        "project_id": source_pkg["project_id"],
        "title": source_pkg["title"],
        "passage": source_pkg.get("bible_verse") or "",
        "source_url": source_pkg.get("source_url") or "",
        "file_sha256": source_pkg.get("file_sha256") or "",
        "units": units_brief,
        "_valid_nodes_by_unit": valid_nodes_by_unit,
        "_core_claims_by_unit": core_claims_by_unit,
        "_node_excerpts_by_unit": node_excerpts_by_unit,
    }


def generate_notes_reading_deck(brief: dict[str, Any], gpt_client: Any) -> dict[str, Any]:
    """Generate a structured ``reading_deck.json`` directly from the verified argument brief."""
    model_payload = {k: v for k, v in brief.items() if not k.startswith("_")}
    return gpt_client.generate_json(
        system_prompt=DECK_GENERATION_PROMPT,
        user_prompt=json.dumps(model_payload, ensure_ascii=False),
        json_schema=READING_DECK_SCHEMA,
    )


def validate_notes_reading_deck(deck: dict[str, Any], brief: dict[str, Any]) -> dict[str, Any]:
    """Deterministically validate node references, core claim coverage, and voice rules."""
    valid_by_unit: dict[str, set[str]] = brief["_valid_nodes_by_unit"]
    core_claims_by_unit: dict[str, set[str]] = brief["_core_claims_by_unit"]

    invalid_refs: list[str] = []
    covered_core_claims: set[tuple[str, str]] = set()
    forbidden_voice_hits: list[str] = []
    layouts_used: Counter[str] = Counter()

    all_core_claims: set[tuple[str, str]] = {
        (uid, cid) for uid, cids in core_claims_by_unit.items() for cid in cids
    }

    for slide in deck.get("slides") or []:
        sid = slide["slide_id"]
        uid = slide["source_unit_id"]
        layouts_used[slide["layout"]] += 1
        if uid not in valid_by_unit:
            invalid_refs.append(f"{sid}: unknown unit {uid}")
            continue
        for nid in slide.get("source_node_ids") or []:
            if nid not in valid_by_unit[uid]:
                invalid_refs.append(f"{sid}: {uid}/{nid} not found")
            elif (uid, nid) in all_core_claims:
                covered_core_claims.add((uid, nid))

        blob = "\n".join(
            [
                slide.get("title", ""),
                slide.get("banner", ""),
                slide.get("callout", ""),
                *(slide.get("reading_notes") or []),
            ]
        )
        for phrase in hlr.FORBIDDEN_LECTURE_VOICE_PHRASES:
            if phrase in blob:
                forbidden_voice_hits.append(f"{sid}: {phrase}")

    total_core = len(all_core_claims)
    covered_count = len(covered_core_claims)
    pct = round(100.0 * covered_count / total_core, 1) if total_core else 100.0

    return {
        "slide_count": len(deck.get("slides") or []),
        "layouts_used": dict(layouts_used),
        "core_claims_total": total_core,
        "core_claims_covered": covered_count,
        "core_claim_coverage_pct": pct,
        "invalid_refs": invalid_refs,
        "forbidden_voice_hits": forbidden_voice_hits,
        "passed": len(invalid_refs) == 0 and len(forbidden_voice_hits) == 0,
    }


def _render_slide_body(slide: dict[str, Any]) -> str:
    layout = slide["layout"]
    parts: list[str] = []

    if slide.get("banner"):
        banner_cls = "word-banner" if layout == "word_study_split" else "greek-banner"
        parts.append(f'<div class="{banner_cls}">{hlr._format_inline(slide["banner"], style_refs=True)}</div>')

    if layout in ("comparison_table", "table_callout") and slide.get("table_headers"):
        ths = "".join(f"<th>{hlr._format_inline(h)}</th>" for h in slide["table_headers"])
        trs = []
        for row in slide.get("table_rows") or []:
            tds = "".join(f"<td>{hlr._format_inline(cell, style_refs=True)}</td>" for cell in row)
            trs.append(f"<tr>{tds}</tr>")
        parts.append(
            f'<div class="table-wrap"><table class="slide-table"><thead><tr>{ths}</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table></div>'
        )

    if layout == "three_cards" and slide.get("cards"):
        card_html = []
        for idx, c in enumerate(slide["cards"], 1):
            card_html.append(
                f'<div class="card-box"><div class="card-num">0{idx}</div>'
                f'<div class="box-h">{hlr._format_inline(c["heading"])}</div>'
                f'<p>{hlr._format_inline(c["body"], style_refs=True)}</p></div>'
            )
        cols = "grid-3" if len(slide["cards"]) >= 3 else "grid-2"
        parts.append(f'<div class="{cols}">{"".join(card_html)}</div>')

    if layout == "four_stage_flow" and slide.get("stages"):
        st_html = []
        for idx, st in enumerate(slide["stages"]):
            cls = "flow-step accent-step" if st.get("accent") else "flow-step"
            lines_html = "<br/>".join(hlr._format_inline(ln, style_refs=True) for ln in (st.get("lines") or []))
            arrow = '<div class="flow-arrow">→</div>' if idx < len(slide["stages"]) - 1 else ""
            st_html.append(
                f'<div class="flow-item"><div class="{cls}">'
                f'<div class="flow-num">{hlr._format_inline(st["label"])}</div>'
                f"<p>{lines_html}</p></div>{arrow}</div>"
            )
        parts.append(f'<div class="flow-row">{"".join(st_html)}</div>')

    if layout in ("two_column", "word_study_split") and slide.get("columns"):
        col_html = []
        for col in slide["columns"]:
            box_cls = "box accent-box" if col.get("highlight") else "box"
            lis = "".join(
                f"<li>{hlr._format_inline(b, style_refs=True)}</li>" for b in (col.get("bullets") or [])
            )
            foot = (
                f'<div class="mini-note">{hlr._format_inline(col["footnote"], style_refs=True)}</div>'
                if col.get("footnote")
                else ""
            )
            col_html.append(
                f'<div class="{box_cls}"><div class="box-h">{hlr._format_inline(col["heading"])}</div>'
                f"<ul>{lis}</ul>{foot}</div>"
            )
        parts.append(f'<div class="grid-2">{"".join(col_html)}</div>')

    if slide.get("callout"):
        parts.append(
            f'<div class="callout-bar"><span class="callout-icon">✦</span>'
            f'<div>{hlr._format_inline(slide["callout"], style_refs=True)}</div></div>'
        )

    return "\n".join(parts)


def render_notes_reading_deck_html(deck: dict[str, Any], brief: dict[str, Any]) -> str:
    """Render an interactive Visual Reading Deck HTML matching the ChapterListener / ChapterSlide PPT style.

    Uses zero internal IDs (no ``U01``, ``B001``, ``單元``, ``母本``, ``final.md``) on screen,
    renders dark ``slate-950`` + ``amber`` PPT slides paired with a ``stone-50`` left sidebar,
    and directly displays the verbatim ``釋經筆記`` passages right beneath each slide.
    """
    excerpts_by_unit: dict[str, dict[str, list[dict[str, Any]]]] = brief["_node_excerpts_by_unit"]
    unit_title_map = {u["unit_id"]: u["title"] for u in brief["units"]}
    source_url = brief.get("source_url") or ""
    full_source_href = f"https://dallas-hlc.org{source_url}" if source_url.startswith("/") else source_url

    slides = deck.get("slides") or []
    total = len(slides)

    # Sidebar section navigation (pure Chinese titles, zero internal codes)
    unit_first_slide: dict[str, int] = {}
    unit_slide_count: Counter[str] = Counter()
    for idx, sl in enumerate(slides):
        uid = sl["source_unit_id"]
        unit_first_slide.setdefault(uid, idx)
        unit_slide_count[uid] += 1

    sidebar_items_html = []
    for u in brief["units"]:
        uid = u["unit_id"]
        if uid not in unit_first_slide:
            continue
        unit_slides = [(i, s) for i, s in enumerate(slides) if s["source_unit_id"] == uid]
        sub_links = ""
        if len(unit_slides) > 1:
            sub_btns = "".join(
                f'<button class="sub-nav-item" data-slide-idx="{si}">'
                f'<span class="sub-dot"></span>{html.escape(s["title"])}</button>'
                for si, s in unit_slides
            )
            sub_links = f'<div class="sub-nav-list">{sub_btns}</div>'
        sidebar_items_html.append(
            f'<div class="nav-group" data-unit="{uid}">'
            f'<button class="nav-item" data-unit="{uid}" data-slide-idx="{unit_first_slide[uid]}">'
            f'<div class="nav-title">{html.escape(u["title"])}</div>'
            f'<div class="nav-sub">{unit_slide_count[uid]} 頁投影片</div></button>'
            f"{sub_links}</div>"
        )

    slide_cards_html: list[str] = []
    for idx, sl in enumerate(slides):
        uid = sl["source_unit_id"]
        sec_title = unit_title_map.get(uid, "")
        body_html = _render_slide_body(sl)
        notes_html = "".join(
            f"<p>{hlr._format_inline(p, style_refs=True)}</p>" for p in (sl.get("reading_notes") or [])
        )

        # Deduplicated verbatim 釋經筆記 paragraphs for this slide (zero internal block IDs)
        seen_bids: set[str] = set()
        excerpt_blocks: list[dict[str, Any]] = []
        u_map = excerpts_by_unit.get(uid) or {}
        for nid in sl.get("source_node_ids") or []:
            for blk in u_map.get(nid) or []:
                if blk["block_id"] not in seen_bids:
                    seen_bids.add(blk["block_id"])
                    excerpt_blocks.append(blk)

        excerpts_html = []
        last_subheading = ""
        for blk in excerpt_blocks:
            hpath = [h for h in (blk.get("heading_path") or []) if h != sec_title]
            sub = " · ".join(hpath[-2:]) if hpath else blk.get("section_category", "")
            sub_html = ""
            if sub and sub != last_subheading:
                sub_html = f'<div class="note-subhead">{html.escape(sub)}</div>'
                last_subheading = sub
            txt_cls = "note-quote" if blk.get("block_kind") == "scripture_quote" else "note-para"
            excerpts_html.append(f'{sub_html}<div class="{txt_cls}">{html.escape(blk["text"])}</div>')

        orig_link = (
            f'<a class="orig-link" href="{html.escape(full_source_href)}" target="_blank" rel="noopener">'
            f"查看完整釋經筆記 ↗</a>"
            if full_source_href
            else ""
        )

        next_title = slides[idx + 1]["title"] if idx + 1 < total else ""
        next_label = f"下一頁：{next_title}" if next_title else "已到本章最後一頁"
        dots_html = "".join(
            f'<button class="dot-btn{" active" if di == idx else ""}" data-slide-idx="{di}" '
            f'title="第 {di + 1} 頁：{html.escape(slides[di]["title"])}" aria-label="第 {di + 1} 頁"></button>'
            for di in range(total)
        )

        slide_cards_html.append(
            f"""<article class="slide-shell" data-index="{idx}" data-unit="{uid}">
  <section class="ppt-stage">
    <div class="ppt-topbar">
      <span class="ppt-tag">{html.escape(sl["tag"])}</span>
      <span class="ppt-counter">{idx + 1} / {total}</span>
    </div>
    <h2 class="ppt-title">{hlr._format_inline(sl["title"])}</h2>
    <div class="ppt-body">{body_html}</div>
    <div class="ppt-footer">
      <span>{html.escape(sec_title)}</span>
      <span>要點為編輯整理，非原話</span>
    </div>
  </section>
  <div class="stage-pager" aria-label="投影片換頁">
    <button class="stage-btn stage-prev" data-slide-idx="{max(0, idx - 1)}" {"disabled" if idx == 0 else ""}>← 上一頁</button>
    <div class="stage-center">
      <div class="dot-row">{dots_html}</div>
      <div class="stage-hint">第 {idx + 1} / {total} 頁{(" · " + html.escape(next_label)) if next_title else " · 已到最後一頁"}</div>
    </div>
    <button class="stage-btn stage-next" data-slide-idx="{min(total - 1, idx + 1)}" {"disabled" if idx == total - 1 else ""}>下一頁 →</button>
  </div>
  <section class="notes-panel">
    <div class="notes-panel-head">
      <span class="notes-panel-title">釋經筆記</span>
      {orig_link}
    </div>
    <div class="guide-strip">
      <span class="guide-badge">精讀導言</span>
      <div class="guide-text">{notes_html}</div>
    </div>
    <div class="verbatim-notes">{"".join(excerpts_html)}</div>
  </section>
</article>"""
        )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(deck["deck_title"])} · 釋經筆記</title>
<style>
  :root {{
    --stone-50: #fafaf9;
    --stone-100: #f5f5f4;
    --stone-200: #e7e5e4;
    --stone-300: #d6d3d1;
    --stone-500: #78716c;
    --stone-600: #57534e;
    --stone-900: #1c1917;
    --slate-950: #020617;
    --slate-900: #0f172a;
    --slate-800: #1e293b;
    --slate-700: #334155;
    --slate-400: #94a3b8;
    --slate-200: #e2e8f0;
    --slate-100: #f1f5f9;
    --amber-100: #fef3c7;
    --amber-200: #fde68a;
    --amber-300: #fcd34d;
    --amber-400: #fbbf24;
    --amber-600: #d97706;
    --amber-900: #78350f;
    --amber-950: #451a03;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--stone-100);
    color: var(--stone-900);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
    line-height: 1.65;
  }}
  .app-shell {{
    min-height: 100vh;
    display: grid;
    grid-template-columns: 19rem minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
  }}
  .app-header {{
    grid-column: 1 / -1;
    position: sticky;
    top: 0;
    z-index: 30;
    background: #ffffff;
    border-bottom: 1px solid var(--stone-200);
    padding: 12px 24px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
  }}
  .header-left {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .brand-title {{
    margin: 0;
    font-family: "Songti TC", "Noto Serif TC", Georgia, serif;
    font-size: 20px;
    font-weight: 700;
    color: var(--stone-900);
  }}
  .source-badge {{
    display: inline-block;
    background: var(--amber-100);
    color: var(--amber-900);
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 12px;
    font-weight: 600;
  }}
  .brand-sub {{ font-size: 13px; color: var(--stone-500); }}
  .controls {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .btn {{
    border: 1px solid var(--stone-300);
    background: #fff;
    color: var(--stone-900);
    padding: 6px 13px;
    border-radius: 999px;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    transition: background .15s, border-color .15s;
  }}
  .btn:hover {{ background: var(--stone-100); }}
  .btn.active {{
    background: var(--stone-900);
    color: #fff;
    border-color: var(--stone-900);
    font-weight: 600;
  }}
  .btn:disabled {{ opacity: 0.35; cursor: not-allowed; }}
  .sidebar {{
    background: var(--stone-50);
    border-right: 1px solid var(--stone-200);
    padding: 18px 14px;
    overflow-y: auto;
    position: sticky;
    top: 57px;
    height: calc(100vh - 57px);
  }}
  .sidebar-label {{
    font-size: 12px;
    font-weight: 700;
    color: var(--stone-500);
    letter-spacing: 0.06em;
    padding: 0 10px 10px;
  }}
  .nav-item {{
    width: 100%;
    text-align: left;
    border: none;
    background: transparent;
    border-radius: 10px;
    padding: 10px 12px;
    margin-bottom: 4px;
    cursor: pointer;
    color: var(--stone-600);
    transition: background .15s;
  }}
  .nav-item:hover {{ background: rgba(231, 229, 228, 0.65); }}
  .nav-item.current {{
    background: rgba(254, 243, 199, 0.78);
    color: var(--amber-950);
  }}
  .nav-title {{ font-size: 14.5px; font-weight: 600; line-height: 1.45; }}
  .nav-sub {{ font-size: 12px; color: var(--stone-500); margin-top: 2px; }}
  .nav-group {{ margin-bottom: 6px; }}
  .nav-item.current .nav-sub {{ color: var(--amber-900); }}
  .sub-nav-list {{
    display: none;
    padding: 4px 0 4px 12px;
    margin-left: 10px;
    border-left: 2px solid var(--amber-300);
  }}
  .nav-group.current .sub-nav-list {{ display: block; }}
  .sub-nav-item {{
    width: 100%;
    text-align: left;
    border: none;
    background: transparent;
    padding: 6px 8px;
    border-radius: 7px;
    font-size: 13px;
    color: var(--stone-600);
    cursor: pointer;
    display: flex;
    align-items: flex-start;
    gap: 7px;
    line-height: 1.4;
  }}
  .sub-nav-item:hover {{ background: rgba(231, 229, 228, 0.7); color: var(--stone-900); }}
  .sub-nav-item.active {{ color: var(--amber-950); font-weight: 700; background: rgba(254, 243, 199, 0.55); }}
  .sub-dot {{
    width: 6px; height: 6px; border-radius: 999px;
    background: var(--stone-300); margin-top: 6px; flex-shrink: 0;
  }}
  .sub-nav-item.active .sub-dot {{ background: var(--amber-600); }}
  .stage-pager {{
    margin-top: 12px;
    background: #ffffff;
    border: 1px solid var(--stone-200);
    border-radius: 12px;
    padding: 10px 14px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    box-shadow: 0 2px 8px rgba(28, 25, 23, 0.05);
  }}
  body:not(.deck-mode) .stage-pager {{ display: none; }}
  .stage-btn {{
    border: none;
    border-radius: 10px;
    padding: 10px 18px;
    font-size: 14px;
    font-weight: 700;
    cursor: pointer;
    white-space: nowrap;
    transition: transform .1s, background .15s;
  }}
  .stage-prev {{
    background: var(--stone-100);
    color: var(--stone-900);
    border: 1px solid var(--stone-300);
  }}
  .stage-prev:hover:not(:disabled) {{ background: var(--stone-200); }}
  .stage-next {{
    background: var(--amber-600);
    color: #ffffff;
    box-shadow: 0 2px 8px rgba(217, 119, 6, 0.32);
  }}
  .stage-next:hover:not(:disabled) {{ background: #b45309; }}
  .stage-btn:disabled {{ opacity: 0.32; cursor: not-allowed; box-shadow: none; }}
  .stage-center {{ flex: 1; text-align: center; min-width: 0; }}
  .dot-row {{ display: flex; justify-content: center; gap: 6px; flex-wrap: wrap; margin-bottom: 4px; }}
  .dot-btn {{
    width: 9px; height: 9px; border-radius: 999px; border: none; padding: 0;
    background: var(--stone-300); cursor: pointer; transition: width .15s, background .15s;
  }}
  .dot-btn.active {{ width: 22px; background: var(--amber-600); }}
  .dot-btn:hover:not(.active) {{ background: var(--stone-500); }}
  .stage-hint {{
    font-size: 12.5px; color: var(--stone-600);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }}
  .main-pane {{
    padding: 20px 28px 48px;
    max-width: 1020px;
    width: 100%;
    margin: 0 auto;
  }}
  .slide-shell {{ margin-bottom: 32px; }}
  body.deck-mode .slide-shell {{ display: none; }}
  body.deck-mode .slide-shell.active {{ display: block; }}

  /* Dark slate PPT stage matching ChapterSlide.tsx */
  .ppt-stage {{
    background: var(--slate-950);
    color: var(--slate-100);
    border-radius: 14px;
    padding: 28px 36px 20px;
    box-shadow: inset 0 2px 6px rgba(0, 0, 0, 0.35), 0 8px 24px rgba(2, 6, 23, 0.14);
    display: flex;
    flex-direction: column;
    gap: 18px;
  }}
  .ppt-topbar {{
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .ppt-tag {{
    display: inline-block;
    background: rgba(252, 211, 77, 0.15);
    color: var(--amber-200);
    border: 1px solid rgba(252, 211, 77, 0.3);
    font-size: 12px;
    font-weight: 600;
    padding: 2px 10px;
    border-radius: 999px;
  }}
  .ppt-counter {{ font-size: 12px; color: var(--slate-400); font-family: ui-monospace, SFMono-Regular, monospace; }}
  .ppt-title {{
    margin: 0;
    font-family: "Songti TC", "Noto Serif TC", Georgia, serif;
    font-size: 28px;
    line-height: 1.35;
    font-weight: 600;
    color: #ffffff;
  }}
  .greek-banner, .word-banner {{
    background: rgba(15, 23, 42, 0.92);
    border: 1px solid rgba(251, 191, 36, 0.32);
    border-left: 4px solid var(--amber-400);
    color: #fff;
    border-radius: 10px;
    padding: 12px 18px;
    margin-bottom: 16px;
    font-size: 16px;
    font-weight: 600;
  }}
  .word-banner {{
    font-size: 21px;
    text-align: center;
    padding: 15px 20px;
  }}
  .greek {{ font-family: "Times New Roman", "Gentium Plus", Georgia, serif; color: var(--amber-300); font-weight: 600; }}
  .hebrew {{ font-family: "Times New Roman", "SBL Hebrew", Georgia, serif; color: var(--amber-300); font-weight: 700; direction: rtl; unicode-bidi: isolate; }}
  .ref {{ color: var(--slate-400); font-size: 0.92em; }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }}
  .grid-3 {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }}
  .box, .card-box {{
    background: rgba(15, 23, 42, 0.85);
    border: 1px solid var(--slate-800);
    border-radius: 12px;
    padding: 16px 18px;
  }}
  .accent-box {{
    background: rgba(251, 191, 36, 0.08);
    border-color: rgba(251, 191, 36, 0.35);
  }}
  .card-num {{
    font-family: ui-monospace, SFMono-Regular, monospace;
    font-size: 12px;
    font-weight: 700;
    color: var(--amber-400);
    margin-bottom: 4px;
  }}
  .box-h {{
    font-size: 16px;
    font-weight: 700;
    color: #ffffff;
    margin-bottom: 10px;
    padding-bottom: 6px;
    border-bottom: 1px solid rgba(148, 163, 184, 0.2);
  }}
  .box ul {{ margin: 0; padding-left: 18px; color: var(--slate-200); }}
  .box li {{ margin-bottom: 7px; font-size: 15px; }}
  .card-box p {{ margin: 0; font-size: 14.5px; color: var(--slate-200); }}
  .mini-note {{
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px dashed rgba(148, 163, 184, 0.25);
    font-size: 12.5px;
    color: var(--amber-200);
    opacity: 0.85;
  }}
  .table-wrap {{ overflow-x: auto; }}
  .slide-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 14.5px;
    border-radius: 10px;
    overflow: hidden;
    border: 1px solid var(--slate-800);
  }}
  .slide-table th {{
    background: var(--slate-900);
    color: var(--amber-200);
    text-align: left;
    padding: 10px 14px;
    font-weight: 600;
    border-bottom: 1px solid var(--slate-700);
  }}
  .slide-table td {{
    padding: 10px 14px;
    border-bottom: 1px solid var(--slate-800);
    vertical-align: top;
    color: var(--slate-100);
    background: rgba(15, 23, 42, 0.55);
  }}
  .slide-table tr:nth-child(even) td {{ background: rgba(30, 41, 59, 0.35); }}
  .flow-row {{ display: flex; align-items: stretch; gap: 8px; }}
  .flow-item {{ flex: 1; display: flex; align-items: center; gap: 8px; }}
  .flow-step {{
    flex: 1;
    height: 100%;
    background: rgba(15, 23, 42, 0.85);
    border: 1px solid var(--slate-800);
    border-radius: 12px;
    padding: 14px;
  }}
  .flow-step.accent-step {{
    background: rgba(251, 191, 36, 0.12);
    border-color: rgba(251, 191, 36, 0.45);
  }}
  .flow-num {{
    font-size: 13.5px;
    font-weight: 700;
    color: var(--amber-300);
    margin-bottom: 6px;
  }}
  .flow-step p {{ margin: 0; font-size: 13.5px; line-height: 1.55; color: var(--slate-100); }}
  .flow-arrow {{ font-size: 18px; font-weight: 700; color: var(--amber-400); flex-shrink: 0; }}
  .callout-bar {{
    margin-top: 16px;
    display: flex;
    align-items: flex-start;
    gap: 10px;
    background: rgba(251, 191, 36, 0.12);
    border-left: 3px solid var(--amber-400);
    border-radius: 0 10px 10px 0;
    padding: 11px 16px;
    font-size: 15px;
    font-weight: 600;
    color: var(--amber-100);
  }}
  .callout-icon {{ color: var(--amber-400); font-size: 14px; margin-top: 2px; }}
  .ppt-footer {{
    margin-top: 4px;
    padding-top: 10px;
    border-top: 1px solid rgba(148, 163, 184, 0.16);
    display: flex;
    justify-content: space-between;
    font-size: 11.5px;
    color: var(--slate-400);
    letter-spacing: 0.04em;
  }}

  /* Directly expanded 釋經筆記 panel below PPT, matching ChapterListener white transcript panel */
  .notes-panel {{
    margin-top: 14px;
    background: #ffffff;
    border: 1px solid var(--stone-200);
    border-radius: 14px;
    padding: 18px 24px 22px;
  }}
  .notes-panel-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 10px;
    border-bottom: 1px solid var(--stone-200);
    margin-bottom: 14px;
  }}
  .notes-panel-title {{
    font-family: "Songti TC", "Noto Serif TC", Georgia, serif;
    font-size: 17px;
    font-weight: 700;
    color: var(--stone-900);
  }}
  .orig-link {{
    font-size: 13px;
    font-weight: 600;
    color: var(--amber-900);
    text-decoration: none;
  }}
  .orig-link:hover {{ text-decoration: underline; }}
  .guide-strip {{
    background: var(--stone-50);
    border: 1px solid var(--stone-200);
    border-radius: 10px;
    padding: 12px 16px;
    margin-bottom: 16px;
  }}
  .guide-badge {{
    display: inline-block;
    font-size: 11.5px;
    font-weight: 700;
    color: var(--amber-900);
    background: var(--amber-100);
    padding: 1px 8px;
    border-radius: 999px;
    margin-bottom: 6px;
  }}
  .guide-text p {{ margin: 0 0 6px; font-size: 14.5px; color: var(--stone-600); }}
  .guide-text p:last-child {{ margin-bottom: 0; }}
  .guide-text .greek, .guide-text .hebrew {{ color: var(--amber-900); }}
  .verbatim-notes {{ display: flex; flex-direction: column; gap: 10px; }}
  .note-subhead {{
    font-size: 13px;
    font-weight: 700;
    color: var(--stone-500);
    margin-top: 6px;
    letter-spacing: 0.02em;
  }}
  .note-para {{
    font-size: 15.5px;
    color: var(--stone-900);
    line-height: 1.78;
    white-space: pre-wrap;
  }}
  .note-quote {{
    font-size: 15px;
    color: var(--stone-600);
    background: var(--stone-50);
    border-left: 3px solid var(--amber-600);
    padding: 8px 14px;
    border-radius: 0 8px 8px 0;
    line-height: 1.72;
    white-space: pre-wrap;
  }}
  .bottom-pager {{
    display: none;
    margin-top: 20px;
    justify-content: space-between;
    align-items: center;
  }}
  body.deck-mode .bottom-pager {{ display: flex; }}
  .pager-btn {{
    background: var(--stone-900);
    color: #fff;
    border: none;
    padding: 10px 20px;
    border-radius: 999px;
    font-size: 14px;
    font-weight: 600;
    cursor: pointer;
  }}
  .pager-btn:disabled {{ opacity: 0.35; cursor: not-allowed; }}
  @media (max-width: 960px) {{
    .app-shell {{ grid-template-columns: 1fr; }}
    .sidebar {{ display: none; }}
    .main-pane {{ padding: 14px 14px 36px; }}
  }}
  @media (max-width: 720px) {{
    .grid-2, .grid-3 {{ grid-template-columns: 1fr; }}
    .flow-row {{ flex-direction: column; }}
    .flow-arrow {{ transform: rotate(90deg); align-self: center; }}
    .ppt-stage {{ padding: 20px 18px; }}
    .ppt-title {{ font-size: 22px; }}
  }}
  @media print {{
    body {{ background: #fff; }}
    .app-header, .sidebar, .bottom-pager {{ display: none !important; }}
    .app-shell {{ display: block; }}
    body.deck-mode .slide-shell {{ display: block !important; page-break-after: always; }}
    .ppt-stage {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
  }}
</style>
</head>
<body class="deck-mode">
<div class="app-shell">
  <header class="app-header">
    <div class="header-left">
      <h1 class="brand-title">{html.escape(deck["deck_title"])}</h1>
      <span class="source-badge">教授釋經筆記</span>
      <span class="brand-sub">{html.escape(deck["passage"])} · 共 {total} 頁</span>
    </div>
    <div class="controls">
      <button class="btn active" id="btnDeck">投影片模式</button>
      <button class="btn" id="btnScroll">全章展開</button>
      <button class="btn" id="btnPrevTop">← 上一頁</button>
      <button class="btn" id="btnNextTop">下一頁 →</button>
    </div>
  </header>
  <aside class="sidebar" aria-label="章節段落">
    <div class="sidebar-label">本章段落</div>
    {"".join(sidebar_items_html)}
  </aside>
  <main class="main-pane">
    {"".join(slide_cards_html)}
    <div class="bottom-pager">
      <button class="pager-btn" id="btnPrev">← 上一頁</button>
      <span id="pagerLabel" style="font-size:14px;color:#57534e;font-weight:600;">1 / {total}</span>
      <button class="pager-btn" id="btnNext">下一頁 →</button>
    </div>
  </main>
</div>
<script>
(() => {{
  const slides = Array.from(document.querySelectorAll('.slide-shell'));
  const navItems = Array.from(document.querySelectorAll('.nav-item'));
  const navGroups = Array.from(document.querySelectorAll('.nav-group'));
  const subItems = Array.from(document.querySelectorAll('.sub-nav-item'));
  const total = slides.length;
  let cur = 0;

  function show(idx) {{
    cur = Math.max(0, Math.min(total - 1, idx));
    slides.forEach((el, i) => el.classList.toggle('active', i === cur));
    const curUnit = slides[cur]?.dataset.unit;
    navItems.forEach(p => p.classList.toggle('current', p.dataset.unit === curUnit));
    navGroups.forEach(g => g.classList.toggle('current', g.dataset.unit === curUnit));
    subItems.forEach(s => s.classList.toggle('active', Number(s.dataset.slideIdx) === cur));
    document.getElementById('pagerLabel').textContent = `${{cur + 1}} / ${{total}}`;
    document.getElementById('btnPrev').disabled = cur === 0;
    document.getElementById('btnNext').disabled = cur === total - 1;
    document.getElementById('btnPrevTop').disabled = cur === 0;
    document.getElementById('btnNextTop').disabled = cur === total - 1;
    window.scrollTo({{ top: 0, behavior: 'smooth' }});
  }}

  document.querySelectorAll('.stage-btn, .dot-btn, .sub-nav-item').forEach(el => {{
    el.onclick = () => {{
      if (el.disabled) return;
      const target = Number(el.dataset.slideIdx || 0);
      if (document.body.classList.contains('deck-mode')) {{
        show(target);
      }} else {{
        slides[target]?.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
      }}
    }};
  }});

  document.getElementById('btnPrev').onclick = () => show(cur - 1);
  document.getElementById('btnNext').onclick = () => show(cur + 1);
  document.getElementById('btnPrevTop').onclick = () => show(cur - 1);
  document.getElementById('btnNextTop').onclick = () => show(cur + 1);

  document.getElementById('btnDeck').onclick = () => {{
    document.body.classList.add('deck-mode');
    document.getElementById('btnDeck').classList.add('active');
    document.getElementById('btnScroll').classList.remove('active');
    show(cur);
  }};
  document.getElementById('btnScroll').onclick = () => {{
    document.body.classList.remove('deck-mode');
    document.getElementById('btnScroll').classList.add('active');
    document.getElementById('btnDeck').classList.remove('active');
  }};

  navItems.forEach(p => {{
    p.onclick = () => {{
      const target = Number(p.dataset.slideIdx || 0);
      if (document.body.classList.contains('deck-mode')) {{
        show(target);
      }} else {{
        slides[target]?.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
      }}
    }};
  }});

  document.addEventListener('keydown', (e) => {{
    if (!document.body.classList.contains('deck-mode')) return;
    if (e.key === 'ArrowRight' || e.key === 'PageDown') show(cur + 1);
    if (e.key === 'ArrowLeft' || e.key === 'PageUp') show(cur - 1);
  }});

  const params = new URLSearchParams(window.location.search);
  const startSlide = Math.max(1, Number(params.get('slide') || 1)) - 1;
  show(startSlide);
}})();
</script>
</body>
</html>
"""


def render_html_to_pdf(
    html_path: Path,
    pdf_path: Path,
    *,
    chrome_bin: str = hlr.DEFAULT_CHROME_BIN,
) -> Path:
    """Render HTML deck to printable PDF via Headless Chrome."""
    html_path = Path(html_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome_bin,
        "--headless",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path}",
        html_path.as_uri(),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not pdf_path.exists():
        raise RuntimeError(f"Headless Chrome PDF render failed: {proc.stderr.strip()}")
    return pdf_path


def _clean_section_title(raw_title: str, fallback: str = "") -> str:
    """Return a clean reader-facing section title stripped of markdown/internal markers."""
    cleaned = re.sub(r"^\s*#+\s*", "", (raw_title or "").strip())
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned).strip()
    return cleaned or (fallback or "").strip()


def build_reading_deck_api_payload(series_dir: Path) -> dict[str, Any]:
    """Build a reader-safe JSON payload for the web Visual Reading Deck page."""
    series_dir = Path(series_dir)
    deck_path = series_dir / "reading_deck" / "reading_deck.json"
    if not deck_path.is_file():
        raise FileNotFoundError(f"reading_deck.json not found under {series_dir}")
    deck = json.loads(deck_path.read_text(encoding="utf-8"))
    brief = build_notes_argument_brief(series_dir)
    unit_meta = {u["unit_id"]: u for u in brief["units"]}
    excerpts_by_unit = brief["_node_excerpts_by_unit"]
    slides = deck["slides"]

    # Group slides into reader-facing sections (no internal U01/B001 IDs).
    sections: list[dict[str, Any]] = []
    unit_to_section_idx: dict[str, int] = {}
    unit_slide_counts: Counter[str] = Counter(sl["source_unit_id"] for sl in slides)
    unit_slide_seen: Counter[str] = Counter()

    for idx, sl in enumerate(slides):
        uid = sl["source_unit_id"]
        um = unit_meta.get(uid, {})
        sec_title = _clean_section_title(um.get("title", ""), sl.get("tag", ""))
        if uid not in unit_to_section_idx:
            unit_to_section_idx[uid] = len(sections)
            sections.append(
                {
                    "title": sec_title,
                    "first_slide_index": idx,
                    "slide_count": unit_slide_counts[uid],
                    "slides": [],
                }
            )
        sections[unit_to_section_idx[uid]]["slides"].append(
            {"index": idx, "title": sl["title"]}
        )

    public_slides: list[dict[str, Any]] = []
    for idx, sl in enumerate(slides):
        uid = sl["source_unit_id"]
        um = unit_meta.get(uid, {})
        sec_idx = unit_to_section_idx[uid]
        sec_title = sections[sec_idx]["title"]
        unit_slide_seen[uid] += 1

        # Deduplicated verbatim 釋經筆記 blocks tied to this slide's argument nodes.
        seen_bids: set[str] = set()
        excerpts: list[dict[str, Any]] = []
        u_map = excerpts_by_unit.get(uid) or {}
        for nid in sl.get("source_node_ids") or []:
            for ex in u_map.get(nid) or []:
                bid = ex["block_id"]
                if bid in seen_bids:
                    continue
                seen_bids.add(bid)
                excerpts.append(
                    {
                        "section_category": ex.get("section_category") or "釋經",
                        "heading_path": [
                            str(h) for h in (ex.get("heading_path") or []) if str(h).strip()
                        ],
                        "block_kind": ex.get("block_kind") or "prose",
                        "text": ex.get("text") or "",
                    }
                )

        public_slides.append(
            {
                "index": idx,
                "section_index": sec_idx,
                "section_title": sec_title,
                "section_slide_index": unit_slide_seen[uid],
                "section_slide_count": unit_slide_counts[uid],
                "title": sl["title"],
                "banner": sl.get("banner") or "",
                "layout": sl["layout"],
                "table_headers": sl.get("table_headers") or [],
                "table_rows": sl.get("table_rows") or [],
                "columns": sl.get("columns") or [],
                "cards": sl.get("cards") or [],
                "stages": sl.get("stages") or [],
                "callout": sl.get("callout") or "",
                "reading_notes": sl.get("reading_notes") or [],
                "excerpts": excerpts,
            }
        )

    raw_source_url = str(brief.get("source_url") or "")
    full_source_url = (
        f"https://dallas-hlc.org{raw_source_url}"
        if raw_source_url.startswith("/")
        else raw_source_url
    )

    return {
        "series": series_dir.name,
        "deck_title": deck["deck_title"],
        "subtitle": deck.get("subtitle") or "",
        "passage": deck.get("passage") or "",
        "source_url": full_source_url,
        "sections": sections,
        "slides": public_slides,
    }


def run_notes_reading_deck_pipeline(
    series_dir: Path,
    *,
    out_dir: Optional[Path] = None,
    gpt_client: Any = None,
    render_pdf: bool = True,
) -> dict[str, Any]:
    """Generate, validate, and render a Visual Reading Deck for a staged notes series."""
    series_dir = Path(series_dir)
    out_dir = Path(out_dir) if out_dir is not None else (series_dir / "reading_deck")
    out_dir.mkdir(parents=True, exist_ok=True)

    brief = build_notes_argument_brief(series_dir)
    public_brief = {k: v for k, v in brief.items() if not k.startswith("_")}
    _atomic_artifact_write(
        out_dir / "argument_brief.json",
        json.dumps(public_brief, ensure_ascii=False, indent=2).encode("utf-8"),
    )

    deck_path = out_dir / "reading_deck.json"
    if deck_path.exists():
        deck = json.loads(deck_path.read_text(encoding="utf-8"))
    else:
        gpt = gpt_client or sup._build_gpt_client()
        deck = generate_notes_reading_deck(brief, gpt)
        _atomic_artifact_write(
            deck_path,
            json.dumps(deck, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    validation = validate_notes_reading_deck(deck, brief)
    _atomic_artifact_write(
        out_dir / "validation.json",
        json.dumps(validation, ensure_ascii=False, indent=2).encode("utf-8"),
    )

    html_content = render_notes_reading_deck_html(deck, brief)
    html_path = out_dir / "reading_deck.html"
    _atomic_artifact_write(html_path, html_content.encode("utf-8"))

    pdf_path: Optional[Path] = None
    if render_pdf:
        pdf_path = render_html_to_pdf(html_path, out_dir / "reading_deck.pdf")

    return {
        "schema_version": SCHEMA_VERSION,
        "project_id": brief["project_id"],
        "deck_title": deck["deck_title"],
        "validation": validation,
        "html_path": str(html_path),
        "pdf_path": str(pdf_path) if pdf_path else None,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build Visual Reading Deck for a notes_manuscript series")
    parser.add_argument("--series-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--no-pdf", action="store_true")
    args = parser.parse_args(argv)
    res = run_notes_reading_deck_pipeline(
        args.series_dir,
        out_dir=args.out_dir,
        render_pdf=not args.no_pdf,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
