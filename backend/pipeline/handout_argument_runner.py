"""End-to-end argument-layer pipeline for scanned exegesis handouts (``exegesis_handout``) (#986).

Pipeline stages:
  1. Deterministic ``handout_source.build_handout_source_package`` (strip headers, join cross-page
     lines, separate ``printed`` vs ``margin_note``, keep tables & logic outlines atomic).
  2. Thematic unit segmentation (GPT-6.1-sol via Codex subscription).
  3. Handout argument extraction & linking with ``HANDOUT_RULES`` (zero classroom inference,
     preserve parenthetical Greek/Hebrew notes & ultra-short claims, preserve tables & logic chains,
     explicit ``layer`` tagging for ``margin_note``).
  4. Standard Fidelity (Jev prefilter + subscription reviewer) + Round-trip (Stage 1-3) + Triage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from backend.pipeline import argument_fidelity as fidelity
from backend.pipeline import argument_roundtrip_verify as roundtrip
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline import handout_source as hs
from backend.pipeline import series_unit_pipeline as sup
from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write

EDGE_TYPES = ["supports", "answers", "refutes", "qualifies", "illustrates", "contextualizes"]
NODE_KINDS = ["claim", "evidence", "observation", "example", "position", "question"]

HANDOUT_SEGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["units"],
    "properties": {
        "units": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["unit_id", "title", "passage", "first_block", "last_block", "rationale"],
                "properties": {
                    "unit_id": {"type": "string"},
                    "title": {"type": "string"},
                    "passage": {"type": "string"},
                    "first_block": {"type": "string"},
                    "last_block": {"type": "string"},
                    "rationale": {"type": "string"},
                },
            },
        }
    },
}

HANDOUT_SEGMENT_PROMPT = (
    "你是聖經釋經講義的結構切分專家。輸入是一份王守仁教授課程講義按印刷頁碼解析出的有序區塊清單（B001..Bnnn）。\n"
    "請將連續區塊按『核心論證主題』切分為無重疊、100% 覆蓋全部區塊的邏輯單元（U01, U02...）：\n"
    "1. 圍繞同一個大主題與連續論證脈絡的經文段落（例如整段圍繞『進入神的安息』的來 3:11–4:11）必須合在同一個單元內，不可硬拆成兩個單元。\n"
    "2. 只有當講義明顯轉入下一個獨立段落或總結主題（例如轉入『神的道』與全段思想進展）時才另起新單元。\n"
    "3. 頁首或頁邊筆記（layer=margin_note）保留在其出現位置所屬單元中，不單獨另切單元。\n"
    "4. first_block 與 last_block 必須嚴格對應輸入的 block_id，按升序緊密相接、不漏不重。"
)

HANDOUT_EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["nodes", "edges", "question_states", "gaps"],
    "properties": {
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "kind", "layer", "statement", "at"],
                "properties": {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": NODE_KINDS},
                    "layer": {"type": "string", "enum": ["printed", "margin_note"]},
                    "statement": {"type": "string"},
                    "at": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
                },
            },
        },
        "edges": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["from_id", "to_id", "relation", "reason", "at", "attribution"],
                "properties": {
                    "from_id": {"type": "string"},
                    "to_id": {"type": "string"},
                    "relation": {"type": "string", "enum": EDGE_TYPES},
                    "reason": {"type": "string"},
                    "at": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
                    "attribution": {"type": "string", "enum": ["explicit", "direct_inference", "editorial"]},
                },
            },
        },
        "question_states": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["question_id", "state", "remaining"],
                "properties": {
                    "question_id": {"type": "string"},
                    "state": {"type": "string", "enum": ["answered", "partly_answered", "open"]},
                    "remaining": {"type": "string"},
                },
            },
        },
        "gaps": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["description", "at"],
                "properties": {
                    "description": {"type": "string"},
                    "at": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
                },
            },
        },
    },
}

HANDOUT_EXTRACT_PROMPT = (
    "你是王守仁教授『釋經講義』的論證層整理者。輸入是一段課程講義的有序區塊（位置 1..N），含 printed（印刷正文）、"
    "margin_note（經編輯確認的手寫頁邊筆記）、table（對照表）、logic_outline（教授親寫邏輯鏈）與 inline_notes（經文括號內原文判斷或行內補充）。\n"
    "請嚴格遵守以下五條講義專屬規則（HANDOUT_RULES）：\n"
    "1. **零課堂腦補（最核心）**：講義是上課濃縮骨架，常有只並列經文或希臘文字根卻未寫出推論句的區塊（例如僅列出三節 LXX 經文與同源希臘字，或僅列經文加底線未寫講評）。"
    "對這類留白區塊，只記錄講義明寫的經文／字根並列或標註重點（kind 用 evidence 或 observation），**嚴禁替教授補寫課堂上才展開的神學結論、因果推論或橋接句**；未明寫的橋接如實記在 gaps。\n"
    "2. **括號註記與極短核心斷言必保真**：講義中緊接經文的極短判斷（如 7–15 字：「和民 14:30 吻合」「我們和基督的關係是有條件的」）"
    "與 inline_notes 裡的 parenthetical_exegetical（如「παρακαλεῖτε ἑαυτοὺς not ἀλλήλους 勸別人就是勸自己」）往往是全段最核心主張，"
    "必須抽出為獨立 claim 或 evidence，完整保留希臘文／希伯來文原文關鍵字與原斷言強度，絕不可因混在經文行裡就略過。\n"
    "3. **表格與教授親寫邏輯鏈完整保留，並連通同單元內講義明示的跨區塊承接**：block_kind=table（如詩 95 提問 vs 民 14 回答對照表）與 logic_outline（如來 4:1–11 十三步邏輯、來 3:1–4:14 思想進展）"
    "必須保留其結構對應與先後次序，用 supports/contextualizes 連向對應主張，不可打散成無關碎片。"
    "凡講義同一單元內已明寫跨區塊承接（例如前段定義概念、後段以平行經文或總結經文佐證／回應，或前段提出共同原則、後段以平行對比論證），須補齊 supports／contextualizes 邊，勿留成斷開的相鄰區塊。\n"
    "4. **頁邊手寫筆記分層標記（layer='margin_note'）**：\n"
    "   - 所有來自 margin_note 區塊或 inline_notes 中 kind='margin_supplement' 的內容，其節點必須標記 layer='margin_note'（其餘印刷正文標 layer='printed'），絕不混冒印刷正文。\n"
    "   - 若行內補充明確限定某印刷主張（如 4:3a 旁「現在沒有真實嘗到安息，只是一部份的祝福，尚未完全得到」），建 margin_note 節點並以 relation='qualifies' 連向該印刷主張。\n"
    "   - 若頁首獨立筆記與本頁主經文屬跨段神學聯想（如頁首創 3:22–24 筆記），保留為獨立 margin_note 節點，**不要強行硬連進本頁主論證鏈**。\n"
    "5. **嚴格溯源與編號**：claim 編號為 C001、C002...，其他節點（evidence/observation/example/position/question）編號為 N1、N2...；"
    "at 只填輸入的 1-based 整數位置；不得加入任何講義未寫的外部神學知識或排他半句。"
)


def segment_handout_units(pkg: dict[str, Any], gpt_client: Any) -> list[dict[str, Any]]:
    """Segment handout blocks into contiguous, non-overlapping thematic units."""
    blocks = pkg["blocks"]
    outline = [
        {
            "block_id": b["block_id"],
            "pages": b["pages"],
            "block_kind": b["block_kind"],
            "layer": b["layer"],
            "preview": b["text"][:160],
            **({"inline_notes": b["inline_notes"]} if b.get("inline_notes") else {}),
        }
        for b in blocks
    ]
    payload = {"title": pkg["title"], "blocks": outline}
    raw = gpt_client.generate_json(
        system_prompt=HANDOUT_SEGMENT_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        json_schema=HANDOUT_SEGMENT_SCHEMA,
    )
    id_to_idx = {b["block_id"]: idx for idx, b in enumerate(blocks)}
    units = raw.get("units") or []
    if not units:
        raise ValueError("Handout segmentation returned zero units")
    expected_next = 0
    validated: list[dict[str, Any]] = []
    for idx, u in enumerate(units, 1):
        fb, lb = u["first_block"], u["last_block"]
        if fb not in id_to_idx or lb not in id_to_idx:
            raise ValueError(f"Unknown block_id in unit {u}")
        start, end = id_to_idx[fb], id_to_idx[lb]
        if start != expected_next or end < start:
            raise ValueError(f"Non-contiguous or reversed handout unit: {fb}..{lb} (expected idx {expected_next})")
        unit_blocks = blocks[start : end + 1]
        unit_pages = sorted({p for b in unit_blocks for p in b["pages"]})
        validated.append(
            {
                "unit_id": f"U{idx:02d}",
                "title": u["title"].strip(),
                "passage": u["passage"].strip(),
                "first_block": fb,
                "last_block": lb,
                "block_indices": [start, end],
                "pages": unit_pages,
                "rationale": u["rationale"].strip(),
            }
        )
        expected_next = end + 1
    if expected_next != len(blocks):
        raise ValueError(f"Incomplete handout coverage: ended at {expected_next} of {len(blocks)}")
    return validated


def _unit_sentences(pkg: dict[str, Any], unit_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for b in unit_blocks:
        text = b["text"]
        rows.append(
            {
                "source_id": pkg["project_id"],
                "paragraph": b["block_id"],
                "sentence_id": f"{b['block_id']}#001",
                "time": "",
                "start": 0,
                "end": len(text),
                "modality": "handout_margin" if b["layer"] == "margin_note" else "handout_printed",
                "block_kind": b["block_kind"],
                "layer": b["layer"],
                "pages": b["pages"],
                "page_images": b["page_images"],
                "text": text,
            }
        )
    return rows


def extract_handout_unit(
    pkg: dict[str, Any],
    unit_spec: dict[str, Any],
    gpt_client: Any,
) -> dict[str, Any]:
    """Extract a ``unit_argument_candidate_v1`` graph for one handout unit."""
    start, end = unit_spec["block_indices"]
    unit_blocks = pkg["blocks"][start : end + 1]
    sentences = _unit_sentences(pkg, unit_blocks)

    model_blocks = [
        {
            "pos": i,
            "block_id": b["block_id"],
            "pages": b["pages"],
            "block_kind": b["block_kind"],
            "layer": b["layer"],
            "text": b["text"],
            **({"inline_notes": b["inline_notes"]} if b.get("inline_notes") else {}),
        }
        for i, b in enumerate(unit_blocks, 1)
    ]
    payload = {
        "unit_id": unit_spec["unit_id"],
        "title": unit_spec["title"],
        "passage": unit_spec["passage"],
        "pages": unit_spec["pages"],
        "blocks": model_blocks,
    }
    raw = gpt_client.generate_json(
        system_prompt=HANDOUT_EXTRACT_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        json_schema=HANDOUT_EXTRACT_SCHEMA,
    )

    max_pos = len(sentences)
    nodes: dict[str, dict[str, Any]] = {}
    claims: dict[str, dict[str, Any]] = {}
    for item in raw.get("nodes") or []:
        nid = item["id"].strip()
        if not nid or nid in nodes:
            raise ValueError(f"Duplicate or empty node id: {nid!r}")
        at = sorted(set(int(x) for x in item["at"]))
        if not at or at[0] < 1 or at[-1] > max_pos:
            raise ValueError(f"Out-of-range block position in node {nid}: {at}")
        node_pages = sorted({p for pos in at for p in sentences[pos - 1]["pages"]})
        node_images = list(dict.fromkeys(img for pos in at for img in sentences[pos - 1]["page_images"]))
        node_obj = {
            "kind": item["kind"],
            "layer": item["layer"],
            "statement": item["statement"].strip(),
            "at": at,
            "pages": node_pages,
            "page_images": node_images,
        }
        nodes[nid] = node_obj
        if item["kind"] == "claim":
            claims[nid] = {
                "source_id": pkg["project_id"],
                "statement": node_obj["statement"],
                "at": at,
                "layer": node_obj["layer"],
                "pages": node_pages,
            }

    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    for e in raw.get("edges") or []:
        fid, tid = e["from_id"], e["to_id"]
        if fid not in nodes or tid not in nodes or fid == tid:
            raise ValueError(f"Invalid edge endpoints: {fid} -> {tid}")
        at = sorted(set(int(x) for x in e["at"]))
        if not at or at[0] < 1 or at[-1] > max_pos:
            raise ValueError(f"Out-of-range edge position: {at}")
        key = (fid, tid, e["relation"], e["reason"].strip())
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append(
            {
                "from_id": fid,
                "to_id": tid,
                "relation": e["relation"],
                "reason": e["reason"].strip(),
                "at": at,
                "attribution": e["attribution"],
            }
        )

    return {
        "version": "unit_argument_candidate_v1",
        "source_type": "exegesis_handout",
        "has_audio": False,
        "status": "candidate_with_gaps" if raw.get("gaps") else "candidate",
        "title": unit_spec["title"],
        "passage": unit_spec["passage"],
        "sources": [
            {
                "source_id": pkg["project_id"],
                "file": pkg["file"],
                "file_sha256": pkg["file_sha256"],
                "pages": unit_spec["pages"],
            }
        ],
        "sentences": sentences,
        "claims": claims,
        "nodes": nodes,
        "edges": edges,
        "question_states": list(raw.get("question_states") or []),
        "gaps": list(raw.get("gaps") or []),
        "production_writes": 0,
    }


def run_handout_pipeline(
    project_dir: Path,
    out_series_dir: Path,
    *,
    gpt_client: Any = None,
    review_model: str = sup.DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = True,
    explicit_units: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Run full handout argument pipeline (parse -> segment -> extract -> Fidelity + Round-trip + Triage)."""
    pkg = hs.build_handout_source_package(project_dir)
    out_series_dir = Path(out_series_dir)
    out_series_dir.mkdir(parents=True, exist_ok=True)
    _atomic_artifact_write(
        out_series_dir / "handout-source.json",
        json.dumps(pkg, ensure_ascii=False, indent=2).encode("utf-8"),
    )

    gpt = gpt_client or sup._build_gpt_client()
    seg_path = out_series_dir / "segmentation.json"
    if explicit_units is not None:
        units = explicit_units
    elif seg_path.exists():
        units = json.loads(seg_path.read_text(encoding="utf-8"))["units"]
    else:
        units = segment_handout_units(pkg, gpt)

    segmentation = {
        "version": "handout_unit_segmentation_v1",
        "source_type": "exegesis_handout",
        "series": pkg["title"],
        "sources": [
            {
                "lecture": "H1",
                "source_id": pkg["project_id"],
                "file": pkg["file"],
                "sha256": pkg["file_sha256"],
                "pages": [p["page_num"] for p in pkg["pages"]],
            }
        ],
        "units": units,
    }
    _atomic_artifact_write(seg_path, json.dumps(segmentation, ensure_ascii=False, indent=2).encode("utf-8"))

    judge_client, attr_client = sup._build_review_clients(review_model)
    if wait_on_quota:
        judge_client = sup.QuotaWaitingClient(judge_client)
        attr_client = sup.QuotaWaitingClient(attr_client)

    unit_results: list[dict[str, Any]] = []
    for u in units:
        uid = u["unit_id"]
        udir = out_series_dir / "units" / uid
        udir.mkdir(parents=True, exist_ok=True)
        arg_path = udir / "unit-argument.json"
        if not arg_path.exists():
            candidate = extract_handout_unit(pkg, u, gpt)
            _atomic_artifact_write(arg_path, json.dumps(candidate, ensure_ascii=False, indent=2).encode("utf-8"))
        else:
            candidate = json.loads(arg_path.read_text(encoding="utf-8"))

        # Fidelity prefilter + judge
        fid_dir = udir / "fidelity"
        prefilter_path = fid_dir / "prefilter.json"
        if not prefilter_path.exists():
            ports = artifacts.Models(gpt, udir)
            rows = fidelity.records(candidate)
            risk = fidelity.prefilter(rows, fid_dir, ports)
            pre = fidelity.prefilter_report(rows, risk, candidate=candidate)
            pre["usage"] = fidelity.usage(fid_dir)
            fid_dir.mkdir(parents=True, exist_ok=True)
            prefilter_path.write_text(json.dumps(pre, ensure_ascii=False, indent=1), encoding="utf-8")

        fid_summary_path = udir / "fidelity_summary.json"
        if not fid_summary_path.exists():
            t0 = time.time()
            final_report = fidelity.run_judge(candidate, fid_dir, judge_client)
            sup._write_fidelity_summary(udir, final_report, time.time() - t0)
        fid_summary = json.loads(fid_summary_path.read_text(encoding="utf-8"))

        # Round-trip Stage 1-3
        rt_diff_path = udir / "roundtrip_diff.json"
        rt_attr_path = udir / "roundtrip_attribution.json"
        if not rt_diff_path.exists():
            rt_dir = udir / "roundtrip"
            roundtrip.run_verification(
                arg_path,
                rt_dir,
                reuse_stage1=True,
                reconstructor_client=gpt,
                judge_client=judge_client,
                attributor_client=attr_client,
            )
            shutil.copyfile(rt_dir / "04_structured_diff_report.json", rt_diff_path)
            attr_src = rt_dir / "05_root_cause_attribution.json"
            if attr_src.exists():
                shutil.copyfile(attr_src, rt_attr_path)
        rt_diff = json.loads(rt_diff_path.read_text(encoding="utf-8"))

        clean, reasons = sup.unit_is_clean(fid_summary, rt_diff)
        unit_results.append(
            {
                "unit_id": uid,
                "title": u["title"],
                "pages": u["pages"],
                "nodes": len(candidate["nodes"]),
                "claims": len(candidate["claims"]),
                "margin_nodes": sum(1 for n in candidate["nodes"].values() if n.get("layer") == "margin_note"),
                "edges": len(candidate["edges"]),
                "gaps": len(candidate["gaps"]),
                "fidelity_faithful": fid_summary.get("faithful"),
                "fidelity_total": fid_summary.get("total_nodes"),
                "fidelity_findings": len(fid_summary.get("findings") or []),
                "clean": clean,
                "gate_reasons": reasons,
            }
        )

    return {
        "source_type": "exegesis_handout",
        "project_id": pkg["project_id"],
        "out_dir": str(out_series_dir),
        "units": unit_results,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run argument-layer pipeline on a scanned exegesis handout")
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--review-model", default=sup.DEFAULT_REVIEW_MODEL)
    parser.add_argument("--wait-on-quota", action="store_true")
    args = parser.parse_args(argv)
    res = run_handout_pipeline(
        args.project_dir,
        args.out_dir,
        review_model=args.review_model,
        wait_on_quota=args.wait_on_quota,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
