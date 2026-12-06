"""Argument-driven slide deck, first-person lecture script, and review PDF pipeline for exegesis handouts (#986).

Stages:
  1. Deterministic graph analysis (``build_argument_brief``): loads verified ``unit-argument.json``
     graphs + ``source_package.json``, computes in-degree hub claims, supporting subtrees,
     explicit contrast/principle hubs, atomic tables/logic outlines, margin-note layers, and
     zero-claim juxtaposition-only units.
  2. Structured deck & script generation (``generate_lecture_deck``): calls subscription GPT to
     produce a schema-locked ``lecture_deck.json`` (no raw HTML; every slide bound to exact
     ``source_unit_ids`` and ``source_node_ids``), followed by deterministic validation
     (``validate_lecture_deck``).
  3. Independent fidelity review (``verify_lecture_deck_fidelity``): calls an independent
     subscription review model to audit ``added_theology``, ``missing_hub``,
     ``boundary_violation``, and ``voice_violation``.
  4. Deterministic HTML + Headless Chrome PDF rendering (``render_deck_to_html``,
     ``render_html_to_pdf``): renders structured layouts + original scanned handout appendix.
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

from backend.pipeline import series_unit_pipeline as sup
from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write

DEFAULT_CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

FORBIDDEN_LECTURE_VOICE_PHRASES: tuple[str, ...] = (
    "證明作者",
    "作者在此論證",
    "作者試圖證明",
    "作者要證明",
    "這證明了作者",
)

CONTRAST_MARKERS: tuple[str, ...] = (
    "雖然",
    "不一樣",
    "原則",
    "對照",
    "比較",
    "不是",
    "而是",
    "兩個",
    "兩種",
    "vs",
)

SLIDE_LAYOUTS = [
    "comparison_table",
    "table_callout",
    "two_column",
    "three_cards",
    "four_stage_flow",
    "juxtaposition_and_progression",
    "church_discussion",
]

SLIDE_KINDS = ["lecture", "juxtaposition_only", "church_discussion"]

LECTURE_DECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["deck_title", "subtitle", "slides"],
    "properties": {
        "deck_title": {"type": "string"},
        "subtitle": {"type": "string"},
        "slides": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "slide_id",
                    "kind",
                    "layout",
                    "source_unit_ids",
                    "source_node_ids",
                    "pages",
                    "tag",
                    "title",
                    "banner",
                    "table_headers",
                    "table_rows",
                    "columns",
                    "cards",
                    "stages",
                    "callout",
                    "margin_notes",
                    "script_paragraphs",
                    "standalone_margin_appendix",
                ],
                "properties": {
                    "slide_id": {"type": "string"},
                    "kind": {"type": "string", "enum": SLIDE_KINDS},
                    "layout": {"type": "string", "enum": SLIDE_LAYOUTS},
                    "source_unit_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "source_node_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "pages": {"type": "array", "items": {"type": "integer"}},
                    "tag": {"type": "string"},
                    "title": {"type": "string"},
                    "banner": {"type": "string"},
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
                    "margin_notes": {"type": "array", "items": {"type": "string"}},
                    "script_paragraphs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    },
                    "standalone_margin_appendix": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

FIDELITY_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["passed", "hub_coverage_ok", "summary", "findings"],
    "properties": {
        "passed": {"type": "boolean"},
        "hub_coverage_ok": {"type": "boolean"},
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["slide_id", "category", "severity", "detail", "evidence"],
                "properties": {
                    "slide_id": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": [
                            "added_theology",
                            "missing_hub",
                            "boundary_violation",
                            "voice_violation",
                            "omission",
                        ],
                    },
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "detail": {"type": "string"},
                    "evidence": {"type": "string"},
                },
            },
        },
    },
}


def _build_generation_prompt(include_discussion: bool) -> str:
    discussion_rule = (
        "7. **教會查經延伸頁（必須放在最後一張，kind='church_discussion'，layout='church_discussion'）**：\n"
        "   - 明確在 tag 標註「生活上的應用與小組討論 · 教會查經延伸（非王教授原講義正文）」。\n"
        "   - columns 設為兩欄：左欄「王教授講義已給出的經文依據」只列出原講義已明寫的經文與論點（不可腦補）；"
        "右欄「小組討論問題（教會同工延伸設計）」提出 2–3 個緊扣本段核心警戒與定義的生活應用討論題。\n"
        "   - script_paragraphs **嚴禁使用王教授第一人稱口吻**，必須以「【帶領人說明】本頁為教會查經／小組延伸討論環節，不屬於王守仁教授原講義正文……」開頭，說明帶領重點。\n"
    ) if include_discussion else (
        "7. **不產生教會查經延伸頁**：所有投影片均只覆蓋原講義內容，不要建立 kind='church_discussion' 的投影片。\n"
    )
    return (
        "你是王守仁教授『進階釋經課／神學院講課版』的投影片與講稿編排專家。\n"
        "輸入是已經通過忠實度審查的『論證層結構摘要（argument_brief）』，內含：\n"
        "- 各單元的完整節點（nodes，含 printed 與 margin_note 分層）、推理邊（edges）、高入度樞紐節點（hub_claims）與其支撐子樹、\n"
        "- 顯性對比／共同原則樞紐（contrast_hubs）、原子表格／邏輯大綱（atomic_blocks）、以及零主張的留白並列單元（is_juxtaposition_only）。\n\n"
        "請嚴格遵守以下規則，產出結構化 JSON（不要輸出任何 HTML 標籤，強調文字可用 **粗體**）：\n"
        "1. **以論證層樞紐定專題頁（最核心，切忌按原講義頁碼平鋪切塊）**：\n"
        "   - 先看 `hub_claims` 與 `contrast_hubs`。凡 `contrast_hubs` 標出的高入度雙概念對比＋共同原則樞紐（例如「約書亞時期的安息 vs. 大衛之後／希伯來書所應許的末世天上安息＋共同原則」），\n"
        "     **必須獨立拉出來做成一張專屬的 `layout='comparison_table'` 對比專題頁**，把跨頁支撐它的論證節點（原文用詞、安息內容、所傳福音、成就與時間向度）整合成對照表，並在 `callout` 突出共同原則，絕不可擠在半欄裡！\n"
        "   - 每個高入度論證樞紐與其支撐子樹形成清晰的教學專題頁（通常 6–9 張釋經投影片），讓聽眾一眼看懂整段邏輯推演。\n"
        "2. **100% 節點溯源與 Claim 全覆蓋**：\n"
        "   - 每張投影片的 `source_unit_ids` 與 `source_node_ids` 必須填寫輸入中真實存在的 `unit_id` 與「`unit_id:node_id`」（例如 `U01:C020`、`U01:N12`）。\n"
        "   - 輸入中每一個 `kind='claim'` 節點，都必須至少出現在一張投影片的 `source_node_ids` 裡，且內容真實呈現，不可遺漏。\n"
        "3. **第一人稱教授釋經課口吻（僅限 lecture 與 juxtaposition_only 投影片）**：\n"
        "   - 用王教授在神學院課堂上直接對學生說話的第一人稱口吻（「各位看」「我們往下看」「我提醒大家」「所以希伯來書告訴我們」）。\n"
        "   - **嚴禁**使用「證明作者」「作者在此論證」「作者試圖證明」等第三方評述語氣。\n"
        "   - 保留關鍵希臘文／希伯來文原文詞彙與文本對照，但刪掉重複整節照唸經文；把多步邏輯鏈與舊約佐證濃縮成流暢的口語推論，其餘經文編號放在括號 `（...）` 或投影片欄位裡，不逐字唸出。\n"
        "4. **零腦補與留白邊界**：\n"
        "   - 只能根據輸入的論證節點與原講義文字撰寫，絕不可加入原講義未寫的神學結論或外部補充。\n"
        "   - 凡 `is_juxtaposition_only=true`（0 個 claim，僅並列經文與底線）的單元，不可替教授補寫未講的釋經推論，須在投影片與講稿中明言「原講義本頁僅並列經文，未寫展開講評，故不代為補寫課堂推論」。\n"
        "5. **手寫頁邊筆記分層保真**：\n"
        "   - 凡 `layer='margin_note'` 且以 `qualifies` 連向主主張的行內補充，須放進該頁 `margin_notes` 欄位，並在講稿中以 `【頁邊補充：...】` 標明。\n"
        "   - 凡 `standalone_margin_notes`（如頁首獨立神學筆記，未連入主論證鏈），放進最後一張釋經投影片的 `standalone_margin_appendix`，不可硬連進主線論證。\n"
        "6. **版型選用指引**：\n"
        "   - `comparison_table`：雙概念對比專題頁（填 `table_headers`、`table_rows`、`callout`）。\n"
        "   - `table_callout`：經文結構對照表（如詩 95 提問 vs. 民 14 回答，填 `table_headers`、`table_rows`、`callout`）。\n"
        "   - `three_cards`：語法橫幅＋三點證據（填 `banner`、`cards`）。\n"
        "   - `two_column`：雙欄重點對照（填 `columns` 兩欄，可附 `margin_notes`）。\n"
        "   - `four_stage_flow`：長邏輯鏈四階段推演（填 `stages` 4 個階段）。\n"
        "   - `juxtaposition_and_progression`：並列接續經文＋全段思想進展（填 `columns` 兩欄）。\n"
        + discussion_rule
    )


FIDELITY_REVIEW_PROMPT = (
    "你是王守仁教授聖經講論文庫的獨立忠實度審查員。\n"
    "輸入包含：\n"
    "1. ground_truth：已通過審核的論證層摘要（各單元全部 nodes、hub_claims、contrast_hubs、margin_notes、juxtaposition_only 單元）；\n"
    "2. lecture_deck：剛生成的投影片與講稿 JSON。\n\n"
    "請逐頁嚴格檢查以下五類缺陷：\n"
    "- `added_theology`：投影片或講稿出現 ground_truth 未寫的神學主張、因果推論或外部知識（注：流暢的口語過渡詞如『各位看』『我們往下看』不算腦補；把已存在的同單元節點整合成對照表也不算腦補）。\n"
    "- `missing_hub`：ground_truth 中的高入度樞紐節點或顯性對比樞紐被漏掉或嚴重埋沒。\n"
    "- `boundary_violation`：以下任一違規皆為 high 嚴重度：\n"
    "   (a) `layer='margin_note'` 混冒印刷正文未加標示；\n"
    "   (b) `standalone_margin_notes` 被硬連進主線論證；\n"
    "   (c) `is_juxtaposition_only=true` 的留白經文段被補寫未講的釋經結論；\n"
    "   (d) `kind='church_discussion'` 頁未明確標示「非王教授原講義正文」或冒用王教授第一人稱講稿。\n"
    "- `voice_violation`：`kind='lecture'` 講稿出現「證明作者」「作者在此論證」等第三方學術評述，而非課堂第一人稱口吻。\n"
    "- `omission`：重要的原講義 claim、關鍵希臘文／希伯來文辨析或表格／邏輯鏈主幹遺漏。\n\n"
    "凡無 high 且無 medium 缺陷則 `passed=true`，否則 `passed=false`。請客觀、精準，每條 finding 必須引用具體 slide_id 與證據。"
)


def _node_ref(unit_id: str, node_id: str) -> str:
    return f"{unit_id}:{node_id}"


def build_argument_brief(handout_run_dir: Path) -> dict[str, Any]:
    """Deterministically analyze verified handout argument graphs into a rich brief for slide planning."""
    run_dir = Path(handout_run_dir)
    pkg_path = run_dir / "handout-source.json"
    if not pkg_path.exists():
        pkg_path = run_dir / "source_package.json"
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))

    seg_path = run_dir / "segmentation.json"
    if seg_path.exists():
        seg_raw = json.loads(seg_path.read_text(encoding="utf-8"))
        units_meta = seg_raw["units"] if isinstance(seg_raw, dict) else seg_raw
    else:
        units_meta = json.loads((run_dir / "units.json").read_text(encoding="utf-8"))
    blocks_by_id = {b["block_id"]: b for b in pkg["blocks"]}

    units_brief: list[dict[str, Any]] = []
    all_node_refs: dict[str, dict[str, Any]] = {}
    all_claim_refs: set[str] = set()
    global_hub_claims: list[dict[str, Any]] = []
    global_contrast_hubs: list[dict[str, Any]] = []
    standalone_margin_notes: list[dict[str, Any]] = []

    for u in units_meta:
        uid = u["unit_id"]
        arg_path = run_dir / "units" / uid / "unit-argument.json"
        if not arg_path.exists():
            raise FileNotFoundError(f"Missing unit argument graph: {arg_path}")
        arg = json.loads(arg_path.read_text(encoding="utf-8"))
        nodes: dict[str, dict[str, Any]] = arg.get("nodes") or {}
        edges: list[dict[str, Any]] = arg.get("edges") or []

        in_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        out_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in edges:
            in_edges[e["to_id"]].append(e)
            out_edges[e["from_id"]].append(e)

        node_rows: list[dict[str, Any]] = []
        claim_ids: list[str] = []
        for nid, n in nodes.items():
            ref = _node_ref(uid, nid)
            row = {
                "ref": ref,
                "id": nid,
                "kind": n.get("kind", "claim"),
                "layer": n.get("layer", "printed"),
                "statement": n.get("statement", ""),
                "pages": n.get("pages") or [],
                "in_degree": len(in_edges[nid]),
                "out_degree": len(out_edges[nid]),
            }
            node_rows.append(row)
            all_node_refs[ref] = row
            if row["kind"] == "claim":
                claim_ids.append(nid)
                all_claim_refs.add(ref)
            if row["layer"] == "margin_note" and row["in_degree"] == 0 and row["out_degree"] == 0:
                standalone_margin_notes.append(
                    {
                        "ref": ref,
                        "unit_id": uid,
                        "pages": row["pages"],
                        "statement": row["statement"],
                    }
                )

        # Rank hub claims by connectivity (in_degree primary, total degree secondary)
        ranked_claims = sorted(
            claim_ids,
            key=lambda cid: (len(in_edges[cid]), len(out_edges[cid]), cid),
            reverse=True,
        )
        hub_claims: list[dict[str, Any]] = []
        for cid in ranked_claims:
            indeg = len(in_edges[cid])
            outdeg = len(out_edges[cid])
            if indeg < 2 and len(ranked_claims) > 3:
                continue
            stmt = nodes[cid].get("statement", "")
            supporting = [
                {
                    "ref": _node_ref(uid, e["from_id"]),
                    "relation": e["relation"],
                    "kind": nodes[e["from_id"]].get("kind"),
                    "layer": nodes[e["from_id"]].get("layer"),
                    "statement": nodes[e["from_id"]].get("statement", ""),
                }
                for e in in_edges[cid]
                if e["from_id"] in nodes
            ]
            leads_to = [
                {
                    "ref": _node_ref(uid, e["to_id"]),
                    "relation": e["relation"],
                    "statement": nodes[e["to_id"]].get("statement", ""),
                }
                for e in out_edges[cid]
                if e["to_id"] in nodes
            ]
            hub = {
                "ref": _node_ref(uid, cid),
                "unit_id": uid,
                "in_degree": indeg,
                "out_degree": outdeg,
                "pages": nodes[cid].get("pages") or [],
                "statement": stmt,
                "supporting": supporting,
                "leads_to": leads_to,
            }
            hub_claims.append(hub)
            global_hub_claims.append(hub)

            # Detect explicit contrast / shared-principle hub
            neighbor_text = " ".join([stmt] + [x["statement"] for x in leads_to])
            hits = [m for m in CONTRAST_MARKERS if m in neighbor_text]
            if len(hits) >= 2 and (indeg >= 2 or len(leads_to) >= 1):
                global_contrast_hubs.append(
                    {
                        "ref": hub["ref"],
                        "unit_id": uid,
                        "in_degree": indeg,
                        "markers": hits,
                        "statement": stmt,
                        "supporting_refs": [x["ref"] for x in supporting],
                        "leads_to_refs": [x["ref"] for x in leads_to],
                        "recommendation": "Dedicated comparison_table slide integrating cross-page supporting nodes + shared principle callout",
                    }
                )

        # Atomic blocks (tables / logic_outlines) inside this unit's block range
        start_idx, end_idx = u["block_indices"]
        unit_blocks = pkg["blocks"][start_idx : end_idx + 1]
        atomic_blocks = [
            {
                "block_id": b["block_id"],
                "block_kind": b["block_kind"],
                "pages": b["pages"],
                "text": b["text"],
            }
            for b in unit_blocks
            if b["block_kind"] in ("table", "logic_outline")
        ]

        qualifying_margin_notes = [
            {
                "ref": _node_ref(uid, e["from_id"]),
                "qualifies_ref": _node_ref(uid, e["to_id"]),
                "pages": nodes[e["from_id"]].get("pages") or [],
                "statement": nodes[e["from_id"]].get("statement", ""),
                "target_statement": nodes[e["to_id"]].get("statement", ""),
            }
            for e in edges
            if e["from_id"] in nodes
            and e["to_id"] in nodes
            and nodes[e["from_id"]].get("layer") == "margin_note"
            and e.get("relation") == "qualifies"
        ]

        units_brief.append(
            {
                "unit_id": uid,
                "title": u["title"],
                "passage": u["passage"],
                "pages": u["pages"],
                "is_juxtaposition_only": len(claim_ids) == 0,
                "node_count": len(nodes),
                "claim_count": len(claim_ids),
                "edge_count": len(edges),
                "hub_claims": hub_claims,
                "qualifying_margin_notes": qualifying_margin_notes,
                "atomic_blocks": atomic_blocks,
                "nodes": node_rows,
                "edges": [
                    {
                        "from_ref": _node_ref(uid, e["from_id"]),
                        "to_ref": _node_ref(uid, e["to_id"]),
                        "relation": e["relation"],
                        "reason": e.get("reason", ""),
                    }
                    for e in edges
                ],
                "gaps": arg.get("gaps") or [],
            }
        )

    # Collect unique scanned page images in page order
    page_images_map: dict[int, str] = {}
    for b in pkg["blocks"]:
        for p, img in zip(b.get("pages") or [], b.get("page_images") or []):
            page_images_map.setdefault(int(p), img)

    return {
        "project_id": pkg["project_id"],
        "title": pkg["title"],
        "pages": sorted(page_images_map.keys()) or pkg.get("pages") or [],
        "page_images": {str(p): page_images_map[p] for p in sorted(page_images_map)},
        "units": units_brief,
        "global_hub_claims": sorted(global_hub_claims, key=lambda h: h["in_degree"], reverse=True),
        "global_contrast_hubs": global_contrast_hubs,
        "standalone_margin_notes": standalone_margin_notes,
        "_valid_node_refs": sorted(all_node_refs.keys()),
        "_all_claim_refs": sorted(all_claim_refs),
        "_valid_unit_ids": [u["unit_id"] for u in units_brief],
        "_juxtaposition_unit_ids": [u["unit_id"] for u in units_brief if u["is_juxtaposition_only"]],
    }


def validate_lecture_deck(deck: dict[str, Any], brief: dict[str, Any]) -> dict[str, Any]:
    """Deterministically validate node grounding, claim coverage, voice, and attribution boundaries."""
    valid_nodes = set(brief["_valid_node_refs"])
    all_claims = set(brief["_all_claim_refs"])
    valid_units = set(brief["_valid_unit_ids"])
    juxt_units = set(brief["_juxtaposition_unit_ids"])

    slides = deck.get("slides") or []
    invalid_unit_refs: list[str] = []
    invalid_node_refs: list[str] = []
    covered_nodes: set[str] = set()
    forbidden_voice_hits: list[dict[str, str]] = []
    boundary_errors: list[str] = []
    juxt_covered: set[str] = set()
    comparison_slides: list[str] = []

    for s in slides:
        sid = s["slide_id"]
        kind = s["kind"]
        layout = s["layout"]
        if layout == "comparison_table":
            comparison_slides.append(sid)
        for uid in s.get("source_unit_ids") or []:
            if uid not in valid_units:
                invalid_unit_refs.append(f"{sid}:{uid}")
            if uid in juxt_units:
                juxt_covered.add(uid)
        for nref in s.get("source_node_ids") or []:
            if nref not in valid_nodes:
                invalid_node_refs.append(f"{sid}:{nref}")
            else:
                covered_nodes.add(nref)

        script_joined = "\n".join(s.get("script_paragraphs") or [])
        if kind in ("lecture", "juxtaposition_only"):
            for phrase in FORBIDDEN_LECTURE_VOICE_PHRASES:
                if phrase in script_joined:
                    forbidden_voice_hits.append({"slide_id": sid, "phrase": phrase})
        elif kind == "church_discussion":
            if "非王教授原講義正文" not in (s.get("tag", "") + script_joined):
                boundary_errors.append(f"{sid}: church_discussion missing explicit non-handout disclaimer")

    covered_claims = covered_nodes & all_claims
    missing_claims = sorted(all_claims - covered_claims)
    coverage_pct = round(100.0 * len(covered_claims) / len(all_claims), 1) if all_claims else 100.0

    for juid in sorted(juxt_units - juxt_covered):
        boundary_errors.append(f"juxtaposition_only unit {juid} not referenced by any slide")

    if brief.get("global_contrast_hubs") and not comparison_slides:
        boundary_errors.append("global_contrast_hubs present in argument layer, but no comparison_table slide created")

    ok = (
        not invalid_unit_refs
        and not invalid_node_refs
        and not forbidden_voice_hits
        and not boundary_errors
        and len(missing_claims) == 0
    )
    return {
        "ok": ok,
        "slide_count": len(slides),
        "comparison_slides": comparison_slides,
        "total_claims": len(all_claims),
        "covered_claims": len(covered_claims),
        "claim_coverage_pct": coverage_pct,
        "missing_claims": missing_claims,
        "invalid_unit_refs": invalid_unit_refs,
        "invalid_node_refs": invalid_node_refs,
        "forbidden_voice_hits": forbidden_voice_hits,
        "boundary_errors": boundary_errors,
    }


def generate_lecture_deck(
    brief: dict[str, Any],
    gpt_client: Any,
    *,
    include_discussion: bool = True,
) -> dict[str, Any]:
    """Generate a structured lecture deck JSON directly from the verified argument brief."""
    model_payload = {k: v for k, v in brief.items() if not k.startswith("_")}
    raw = gpt_client.generate_json(
        system_prompt=_build_generation_prompt(include_discussion),
        user_prompt=json.dumps(model_payload, ensure_ascii=False),
        json_schema=LECTURE_DECK_SCHEMA,
    )
    return raw


def verify_lecture_deck_fidelity(
    deck: dict[str, Any],
    brief: dict[str, Any],
    review_client: Any,
) -> dict[str, Any]:
    """Run an independent subscription reviewer to check faithfulness, hub coverage, voice, and boundaries."""
    gt = {k: v for k, v in brief.items() if not k.startswith("_")}
    payload = {"ground_truth": gt, "lecture_deck": deck}
    report = review_client.generate_json(
        system_prompt=FIDELITY_REVIEW_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        json_schema=FIDELITY_REVIEW_SCHEMA,
    )
    findings = report.get("findings") or []
    high_med = [f for f in findings if f.get("severity") in ("high", "medium")]
    report["passed"] = bool(report.get("passed")) and len(high_med) == 0
    return report


# ---------------------------------------------------------------------------
# Deterministic HTML + PDF rendering
# ---------------------------------------------------------------------------

_GREEK_RE = re.compile(r"([\u0370-\u03FF\u1F00-\u1FFF]+(?:\s+[\u0370-\u03FF\u1F00-\u1FFF]+)*)")
_HEBREW_RE = re.compile(r"([\u0590-\u05FF]+(?:\s+[\u0590-\u05FF]+)*)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_MARGIN_INLINE_RE = re.compile(r"(【頁邊補充[：:][^】]+】)")
_VERSE_PAREN_RE = re.compile(
    r"(（[^）]*(?:來|民|詩|創|申|書|出|太|可|路|約|羅|林|加|弗|腓|西|帖|提|門|雅|彼|猶|啟|LXX|v\.\d|\d+:\d+)[^）]*）)"
)


def _format_inline(text: str, *, style_refs: bool = False) -> str:
    """Safely escape text and apply deterministic Greek/Hebrew, bold, margin-note, and ref spans."""
    s = html.escape(text)
    s = _BOLD_RE.sub(r"<strong>\1</strong>", s)
    s = _GREEK_RE.sub(r'<span class="greek">\1</span>', s)
    s = _HEBREW_RE.sub(r'<span class="hebrew">\1</span>', s)
    if style_refs:
        s = _MARGIN_INLINE_RE.sub(r'<span class="margin-inline">\1</span>', s)
        s = _VERSE_PAREN_RE.sub(r'<span class="ref">\1</span>', s)
    return s


def _render_slide_body(slide: dict[str, Any]) -> str:
    layout = slide["layout"]
    parts: list[str] = []

    if slide.get("banner"):
        parts.append(f'<div class="greek-banner">{_format_inline(slide["banner"])}</div>')

    if layout in ("comparison_table", "table_callout") and slide.get("table_headers"):
        ths = "".join(f"<th>{_format_inline(h)}</th>" for h in slide["table_headers"])
        trs = []
        for row in slide.get("table_rows") or []:
            tds = "".join(f"<td>{_format_inline(cell)}</td>" for cell in row)
            trs.append(f"<tr>{tds}</tr>")
        parts.append(
            f'<table class="slide-table"><thead><tr>{ths}</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table>'
        )

    if layout == "three_cards" and slide.get("cards"):
        card_html = []
        for c in slide["cards"]:
            card_html.append(
                f'<div class="box"><div class="box-h">{_format_inline(c["heading"])}</div>'
                f'<p>{_format_inline(c["body"])}</p></div>'
            )
        cols = "grid-3" if len(slide["cards"]) >= 3 else "grid-2"
        parts.append(f'<div class="{cols}">{"".join(card_html)}</div>')

    if layout == "four_stage_flow" and slide.get("stages"):
        st_html = []
        for st in slide["stages"]:
            cls = "flow-step accent-step" if st.get("accent") else "flow-step"
            lines_html = "<br/>".join(_format_inline(ln) for ln in (st.get("lines") or []))
            st_html.append(
                f'<div class="{cls}"><div class="flow-num">{_format_inline(st["label"])}</div>'
                f"<p>{lines_html}</p></div>"
            )
        parts.append(f'<div class="flow-4">{"".join(st_html)}</div>')

    if layout in ("two_column", "juxtaposition_and_progression", "church_discussion") and slide.get("columns"):
        col_html = []
        is_disc = slide["kind"] == "church_discussion"
        for idx, col in enumerate(slide["columns"]):
            if is_disc and idx == 1:
                box_cls = "box discussion-box"
            elif col.get("highlight"):
                box_cls = "box accent-box"
            else:
                box_cls = "box"
            list_tag = "ol" if (is_disc and idx == 1) else "ul"
            list_cls = ' class="disc-list"' if (is_disc and idx == 1) else ""
            lis = "".join(f"<li>{_format_inline(b)}</li>" for b in (col.get("bullets") or []))
            foot = (
                f'<div class="mini-note">{_format_inline(col["footnote"])}</div>'
                if col.get("footnote")
                else ""
            )
            col_html.append(
                f'<div class="{box_cls}"><div class="box-h">{_format_inline(col["heading"])}</div>'
                f"<{list_tag}{list_cls}>{lis}</{list_tag}>{foot}</div>"
            )
        parts.append(f'<div class="grid-2">{"".join(col_html)}</div>')

    if slide.get("margin_notes"):
        for mn in slide["margin_notes"]:
            parts.append(f'<div class="margin-pill">{_format_inline(mn)}</div>')

    if slide.get("callout"):
        parts.append(f'<div class="callout-bar">{_format_inline(slide["callout"])}</div>')

    return "\n".join(parts)


def _img_data_uri(path: Path) -> str:
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    ext = path.suffix.lower().lstrip(".")
    mime = "image/png" if ext == "png" else "image/jpeg"
    return f"data:{mime};base64,{b64}"


def _resolve_default_images_root() -> Optional[Path]:
    data_base = os.getenv("DATA_BASE_DIR")
    if data_base:
        candidate = Path(data_base) / "full_article" / "images" / "scanned_mat"
        if candidate.exists():
            return candidate
    fallback = Path("/opt/homebrew/var/www/church/web/data/full_article/images/scanned_mat")
    return fallback if fallback.exists() else None


def render_deck_to_html(
    deck: dict[str, Any],
    brief: dict[str, Any],
    *,
    images_root: Optional[Path] = None,
) -> str:
    """Deterministically render a validated lecture_deck.json into print-ready HTML."""
    slides = deck.get("slides") or []
    total = len(slides)
    deck_title = deck.get("deck_title") or brief["title"]
    slide_sections: list[str] = []

    for idx, s in enumerate(slides, 1):
        is_disc = s["kind"] == "church_discussion"
        card_cls = "slide-card discussion-card" if is_disc else "slide-card"
        pages = s.get("pages") or []
        pages_lbl = (
            f"教會查經延伸（依據 p.{min(pages)}–{max(pages)}）"
            if is_disc and pages
            else (
                f"原講義 p.{pages[0]}"
                if len(pages) == 1
                else (f"原講義 p.{min(pages)}–{max(pages)}" if pages else "教會查經延伸")
            )
        )
        script_lbl = (
            "帶領人討論引導（教會查經延伸，非王教授原講義講稿）"
            if is_disc
            else "講課稿"
        )
        script_ps = "".join(
            f"<p>{_format_inline(p, style_refs=not is_disc)}</p>"
            for p in (s.get("script_paragraphs") or [])
        )
        appendix_notes = ""
        if s.get("standalone_margin_appendix"):
            joined = "<br/>".join(_format_inline(x) for x in s["standalone_margin_appendix"])
            appendix_notes = (
                '<div class="appendix-note">'
                "<strong>【附錄 · 原講義頁首／獨立手寫筆記（與本段主線分列）】</strong><br/>"
                f"{joined}</div>"
            )
        slide_sections.append(
            f"""
            <section class="sheet">
              <header class="sheet-meta">
                <span>{html.escape(deck_title)} · 幻燈片與講稿審閱版</span>
                <span>{html.escape(pages_lbl)} · Slide {idx:02d} / {total:02d}</span>
              </header>

              <div class="{card_cls}">
                <div class="slide-tag">{_format_inline(s["tag"])}</div>
                <h1 class="slide-title">{_format_inline(s["title"])}</h1>
                <div class="slide-body">{_render_slide_body(s)}</div>
              </div>

              <div class="script-section">
                <div class="script-label">{html.escape(script_lbl)}</div>
                <div class="script-body">{script_ps}{appendix_notes}</div>
              </div>
            </section>
            """
        )

    # Appendix page with original scanned handout thumbnails if available
    img_root = images_root or _resolve_default_images_root()
    appendix_html = ""
    if img_root and brief.get("page_images"):
        thumbs: list[str] = []
        for p_str, rel_path in brief["page_images"].items():
            full_path = img_root / rel_path
            if full_path.exists():
                uri = _img_data_uri(full_path)
                thumbs.append(
                    f"""
                    <figure class="thumb-card">
                      <img src="{uri}" alt="原講義第 {html.escape(p_str)} 頁" />
                      <figcaption>原講義掃描件 · 第 {html.escape(p_str)} 頁（{html.escape(full_path.name)}）</figcaption>
                    </figure>
                    """
                )
        if thumbs:
            pages = brief.get("pages") or []
            p_span = f"p.{min(pages)}–{max(pages)}" if pages else ""
            appendix_html = f"""
            <section class="sheet">
              <header class="sheet-meta">
                <span>{html.escape(deck_title)} · 原始講義對照附錄</span>
                <span>原講義 {html.escape(p_span)} · Appendix</span>
              </header>
              <h2 class="appendix-title">附錄：原始掃描講義對照（{html.escape(p_span)}）</h2>
              <p class="appendix-sub">供同工核對印刷正文、希臘文／希伯來文原文及頁邊手寫補充筆記之忠實度。</p>
              <div class="thumb-grid">{"".join(thumbs)}</div>
            </section>
            """

    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<title>{html.escape(deck_title)}</title>
<style>
  @page {{ size: letter portrait; margin: 14mm 15mm 14mm 15mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: "PingFang TC", "Noto Sans TC", "Hiragino Sans CNS", "Microsoft JhengHei", sans-serif;
    color: #1c1917;
    background: #ffffff;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
  .greek, .hebrew {{
    font-family: "Times New Roman", "Georgia", "Arial Unicode MS", serif;
    color: #7c2d12;
  }}
  .sheet {{
    page-break-after: always;
    display: flex;
    flex-direction: column;
    gap: 11px;
  }}
  .sheet:last-child {{ page-break-after: auto; }}
  .sheet-meta {{
    display: flex;
    justify-content: space-between;
    font-size: 9.5px;
    color: #78716c;
    border-bottom: 1px solid #e7e5e4;
    padding-bottom: 4px;
  }}
  .slide-card {{
    background: linear-gradient(180deg, #faf8f4 0%, #f5f1e8 100%);
    border: 1.5px solid #d6cfc2;
    border-top: 5px solid #1e3a5f;
    border-radius: 10px;
    padding: 14px 17px 11px 17px;
  }}
  .discussion-card {{
    background: linear-gradient(180deg, #f3faf7 0%, #eaf5f0 100%);
    border-color: #b7d8cc;
    border-top-color: #0f766e;
  }}
  .discussion-card .slide-tag {{ color: #0f766e; }}
  .slide-tag {{
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.04em;
    color: #1e3a5f;
    margin-bottom: 4px;
  }}
  .slide-title {{
    margin: 0 0 9px 0;
    font-size: 16.5px;
    line-height: 1.3;
    color: #0f172a;
    font-weight: 800;
  }}
  .slide-body {{ font-size: 11px; line-height: 1.46; }}
  .provenance-bar {{
    margin-top: 8px;
    padding-top: 5px;
    border-top: 1px dashed #d6cfc2;
    font-size: 8.5px;
    color: #78716c;
    word-break: break-all;
  }}
  .greek-banner {{
    background: #ffffff;
    border: 1px solid #d6cfc2;
    border-left: 4px solid #b45309;
    border-radius: 6px;
    padding: 7px 11px;
    margin-bottom: 9px;
    font-size: 11.5px;
  }}
  .grid-3 {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 9px; }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
  .box {{
    background: #ffffff;
    border: 1px solid #e5dfd3;
    border-radius: 7px;
    padding: 9px 11px;
  }}
  .accent-box {{ border-color: #d6c5a3; background: #fffdf8; }}
  .discussion-box {{ border-color: #99d5c9; background: #f8fffd; }}
  .box-h {{ font-size: 11.5px; font-weight: 700; color: #1e3a5f; margin-bottom: 5px; }}
  .discussion-box .box-h {{ color: #0f766e; }}
  .box p {{ margin: 0; }}
  .box ul {{ margin: 0; padding-left: 15px; }}
  .box li {{ margin-bottom: 4px; }}
  .box li:last-child {{ margin-bottom: 0; }}
  .disc-list {{ margin: 0; padding-left: 16px; }}
  .disc-list li {{ margin-bottom: 5px; }}
  .disc-list li:last-child {{ margin-bottom: 0; }}
  .mini-note {{
    margin-top: 7px;
    padding-top: 5px;
    border-top: 1px dashed #d6cfc2;
    font-size: 9.8px;
    color: #57534e;
  }}
  .margin-pill {{
    margin-top: 7px;
    background: #fef3c7;
    border-left: 3px solid #d97706;
    padding: 5px 8px;
    border-radius: 4px;
    font-size: 10px;
    color: #78350f;
  }}
  .slide-table {{
    width: 100%;
    border-collapse: collapse;
    background: #ffffff;
    font-size: 10.6px;
  }}
  .slide-table th {{
    background: #1e3a5f;
    color: #ffffff;
    text-align: left;
    padding: 6px 8px;
    font-weight: 700;
  }}
  .slide-table td {{
    border-bottom: 1px solid #e5dfd3;
    padding: 6px 8px;
    vertical-align: top;
  }}
  .callout-bar {{
    margin-top: 8px;
    background: #fffbeb;
    border: 1px solid #fde68a;
    border-left: 4px solid #d97706;
    border-radius: 6px;
    padding: 7px 10px;
    font-size: 10.8px;
    color: #451a03;
  }}
  .flow-4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }}
  .flow-step {{
    background: #ffffff;
    border: 1px solid #e5dfd3;
    border-radius: 7px;
    padding: 8px 9px;
    font-size: 10.2px;
    line-height: 1.48;
  }}
  .accent-step {{ background: #fffdf5; border-color: #d97706; }}
  .flow-num {{ font-weight: 800; color: #1e3a5f; margin-bottom: 4px; font-size: 10.8px; }}
  .flow-step p {{ margin: 0; }}
  .script-section {{
    background: #ffffff;
    border-top: 1px solid #e7e5e4;
    padding-top: 9px;
  }}
  .script-label {{
    font-size: 10px;
    font-weight: 700;
    color: #44403c;
    margin-bottom: 7px;
    padding-left: 8px;
    border-left: 3px solid #78716c;
  }}
  .script-body {{
    font-size: 11.4px;
    line-height: 1.7;
    color: #292524;
  }}
  .script-body p {{ margin: 0 0 7px 0; text-align: justify; }}
  .script-body p:last-child {{ margin-bottom: 0; }}
  .ref {{ color: #78716c; font-size: 10.2px; }}
  .margin-inline {{
    background: #fef3c7;
    color: #92400e;
    padding: 1px 4px;
    border-radius: 3px;
    font-size: 10.6px;
  }}
  .appendix-note {{
    margin-top: 9px;
    background: #f5f5f4;
    border-left: 3px solid #78716c;
    padding: 6px 10px;
    font-size: 10.2px;
    line-height: 1.5;
    color: #44403c;
    border-radius: 4px;
  }}
  .appendix-title {{ margin: 4px 0 2px 0; font-size: 16px; color: #0f172a; }}
  .appendix-sub {{ margin: 0 0 8px 0; font-size: 10.5px; color: #57534e; }}
  .thumb-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
  .thumb-card {{
    margin: 0;
    border: 1px solid #d6d3d1;
    border-radius: 6px;
    padding: 5px;
    background: #fafaf9;
    text-align: center;
  }}
  .thumb-card img {{ width: 100%; height: 390px; object-fit: contain; display: block; }}
  .thumb-card figcaption {{ margin-top: 4px; font-size: 9.5px; color: #57534e; }}
</style>
</head>
<body>
{"".join(slide_sections)}
{appendix_html}
</body>
</html>
"""


def render_html_to_pdf(
    html_path: Path,
    pdf_path: Path,
    *,
    chrome_bin: str = DEFAULT_CHROME_BIN,
) -> Path:
    """Render an HTML file to PDF via Headless Chrome."""
    chrome = chrome_bin if Path(chrome_bin).exists() else (shutil.which("google-chrome") or shutil.which("chromium"))
    if not chrome:
        raise FileNotFoundError(f"Chrome binary not found at {chrome_bin} or on PATH")
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--print-to-pdf={pdf_path}",
            html_path.resolve().as_uri(),
        ],
        check=True,
    )
    return pdf_path


def _write_text_atomic(path: Path, text: str) -> None:
    _atomic_artifact_write(path, text.encode("utf-8"))


def run_handout_lecture_pipeline(
    handout_run_dir: Path,
    out_dir: Path,
    *,
    images_root: Optional[Path] = None,
    include_discussion: bool = True,
    review_model: str = sup.DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = False,
    skip_fidelity: bool = False,
    skip_pdf: bool = False,
    force: bool = False,
    gpt_client: Any = None,
    review_client: Any = None,
) -> dict[str, Any]:
    """Run the full argument-driven handout lecture slide + script + PDF pipeline."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Stage 1: Deterministic argument-graph brief
    brief = build_argument_brief(handout_run_dir)
    brief_path = out_dir / "argument_brief.json"
    _write_text_atomic(brief_path, json.dumps(brief, ensure_ascii=False, indent=2))

    # Stage 2: Structured lecture deck + script generation
    deck_path = out_dir / "lecture_deck.json"
    if deck_path.exists() and not force:
        deck = json.loads(deck_path.read_text(encoding="utf-8"))
    else:
        gpt = gpt_client or sup._build_gpt_client()
        if wait_on_quota and gpt_client is None:
            gpt = sup.QuotaWaitingClient(gpt)
        deck = generate_lecture_deck(brief, gpt, include_discussion=include_discussion)
        _write_text_atomic(deck_path, json.dumps(deck, ensure_ascii=False, indent=2))

    validation = validate_lecture_deck(deck, brief)
    val_path = out_dir / "deck_validation.json"
    _write_text_atomic(val_path, json.dumps(validation, ensure_ascii=False, indent=2))

    # Stage 3: Independent fidelity review
    fidelity_report: Optional[dict[str, Any]] = None
    fid_path = out_dir / "fidelity_report.json"
    if not skip_fidelity:
        if fid_path.exists() and not force:
            fidelity_report = json.loads(fid_path.read_text(encoding="utf-8"))
        else:
            if review_client is not None:
                rev = review_client
            else:
                rev, _ = sup._build_review_clients(review_model)
                if wait_on_quota:
                    rev = sup.QuotaWaitingClient(rev)
            fidelity_report = verify_lecture_deck_fidelity(deck, brief, rev)
            _write_text_atomic(fid_path, json.dumps(fidelity_report, ensure_ascii=False, indent=2))

    # Stage 4: Deterministic HTML + PDF
    html_str = render_deck_to_html(deck, brief, images_root=images_root)
    html_path = out_dir / "lecture_review.html"
    _write_text_atomic(html_path, html_str)

    pdf_path: Optional[Path] = None
    if not skip_pdf:
        pdf_path = render_html_to_pdf(html_path, out_dir / "lecture_review.pdf")

    return {
        "project_id": brief["project_id"],
        "out_dir": str(out_dir),
        "brief_path": str(brief_path),
        "deck_path": str(deck_path),
        "html_path": str(html_path),
        "pdf_path": str(pdf_path) if pdf_path else None,
        "validation": validation,
        "fidelity": {
            "passed": fidelity_report.get("passed"),
            "hub_coverage_ok": fidelity_report.get("hub_coverage_ok"),
            "findings_count": len(fidelity_report.get("findings") or []),
            "summary": fidelity_report.get("summary"),
        } if fidelity_report else None,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate argument-driven lecture slides, first-person script, and review PDF from handout argument layer"
    )
    parser.add_argument("--handout-run-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--images-root", type=Path, default=None)
    parser.add_argument("--no-discussion", action="store_true")
    parser.add_argument("--review-model", default=sup.DEFAULT_REVIEW_MODEL)
    parser.add_argument("--wait-on-quota", action="store_true")
    parser.add_argument("--skip-fidelity", action="store_true")
    parser.add_argument("--skip-pdf", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    res = run_handout_lecture_pipeline(
        args.handout_run_dir,
        args.out_dir,
        images_root=args.images_root,
        include_discussion=not args.no_discussion,
        review_model=args.review_model,
        wait_on_quota=args.wait_on_quota,
        skip_fidelity=args.skip_fidelity,
        skip_pdf=args.skip_pdf,
        force=args.force,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
