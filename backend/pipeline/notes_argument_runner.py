"""End-to-end argument-layer pipeline for exegesis notes manuscripts (``notes_manuscript``) (#999).

Pipeline stages:
  1. Deterministic ``notes_source.build_notes_source_package`` (enforce ``project_type != "transcript"``
     and exclude ``馬太福音查經`` / ``transcripts_to_manuscript`` editorial views; preserve heading tree,
     atomic ``outline_block`` / ``table`` / ``diagram`` blocks, and ``source_pages`` anchors).
  2. Deterministic ``##`` heading-tree unit segmentation (zero seam-segmentation LLM calls).
  3. Notes argument extraction & linking with ``NOTES_RULES`` (high-precision focus on Exegesis and
     Theology; zero heading duplication; atomic tables/outlines without duplicate prose claims;
     Application and Appendix narrative stories compressed to core principles without story details;
     zero added external theology).
  4. Standard Fidelity (Jev prefilter + independent subscription judge) + Round-trip (Stage 1-3) +
     ``unit_is_clean`` gating.
"""
from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from backend.pipeline import argument_fidelity as fidelity
from backend.pipeline import argument_roundtrip_verify as roundtrip
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline import notes_source as ns
from backend.pipeline import series_unit_pipeline as sup
from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write

EDGE_TYPES = ["supports", "answers", "refutes", "qualifies", "illustrates", "contextualizes"]
NODE_KINDS = ["claim", "evidence", "observation", "example", "position", "question"]

NOTES_EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["nodes", "edges", "question_states", "gaps"],
    "properties": {
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "kind", "statement", "at"],
                "properties": {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": NODE_KINDS},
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

NOTES_EXTRACT_PROMPT = (
    "你是王守仁教授『釋經筆記（母本 final.md）』的高精度論證層整理者。輸入是一段已按標題樹切分的釋經筆記有序句子／結構塊（位置 pos 1..N），"
    "每筆附帶 block_id、block_kind（prose / scripture_quote / outline_block / table / list_block / diagram）、"
    "section_category（釋經 / 神學意義 / 生活應用 / 附錄）與 heading_path。\n"
    "請嚴格遵守以下五條筆記專屬規則（NOTES_RULES）：\n"
    "1. **核心高標聚焦『釋經』與『神學意義』，並補齊跨小節匯聚邊**：\n"
    "   - 釋經與神學意義是全單元的重中之重：必須精準、完整抽出每一條釋經判斷、希臘文／希伯來文原文詞義與文法分析（時態、語氣、連接詞、詞源、LXX 對照）、"
    "平行經文比較、被反駁的錯誤解經立場（kind='position'，邊方向務必由教授的反駁主張 from_id 以 refutes 連向被反駁立場 to_id，絕不可反向），以及神學結論與完整推論鏈（supports / answers / refutes / qualifies / contextualizes）。\n"
    "   - 完整保留關鍵原文詞彙（希臘文／希伯來文）、經文章節出處與原斷言的限定條件（例如條件句、範圍限定），絕不簡化或省略關鍵前提；建立 supports 邊時須經由原文實際給出的中介前提（如文獻／抄本見證），不得跳步誤連。\n"
    "   - **釋經 → 神學意義 跨小節匯聚**：凡同一單元內『神學意義』小節總結、呼應或承接『釋經』小節的多條文本／文法／結構理據，或提出理解本單元主題的概念前提橋梁（如「要理解 X，必先釐清 Y」），必須保留該橋梁並建立由各承重釋經主張連向對應神學核心主張的 supports／contextualizes 邊，不可將釋經理據與神學結論拆成互不相連的孤立分量。\n"
    "2. **結構大綱與對照表原子保留，人工配圖不建節點，且不與展開文重複拆點**：\n"
    "   - block_kind='outline_block'（如整章結構大綱）與 'table'（如平行經文或成對比喻對照表）須作為整體結構證據（evidence 或 observation）連向對應主張，不可打散成無關碎片。\n"
    "   - block_kind='diagram'（特別是 origin='editorial_svg' 的人工編輯配圖）僅屬視覺輔助，**不要為其單獨建立論證節點**，也嚴禁在 statement 中寫入 editorial_svg、輸入未提供等系統元評論字樣。\n"
    "   - 若緊接在表格之後的散文段落只是逐列重複展開同一張表格的內容，須合併支撐同一組核心主張，**嚴禁把表格與展開文重複抽成兩套重複 Claims**。\n"
    "3. **標題與純過渡語零重複建 Claim**：\n"
    "   - heading_path 僅提供結構上下文，絕不因標題或小標題重複建立一條獨立 Claim。\n"
    "   - 純段落鋪陳、引入或過渡語（如「我們來看…」「這些問題指向一個核心任務…」）不升格為主 Claim。\n"
    "4. **『生活應用』不記故事細節；『附錄』論證保前提、掌故不展開細節**：\n"
    "   - 對 section_category='生活應用' 的段落：若原文明確提出核心原則或概念界定（例如區分兩種形態並界定其定義），精簡保留該原則／界定本身並連回前文脈絡；**嚴禁記錄見證或應用故事的場景、經過、人物背景等細節**，不為應用故事拆出細部節點。\n"
    "   - 對 section_category='附錄' 的段落：若屬釋經方法、語法背景、**聖經歷史／地理／文獻背景（如希律王生平史實、死海古卷、羅馬行省制度）**、聖經類比或護教／科學預設論證，**須保留關鍵史實、承重前提、反駁對象與推論橋梁**，並連向對應主張，絕不可只留抽象結論而省略支撐前提；"
    "僅對現代人物掌故或教會見證故事省略經過細節，只留核心原則一句。\n"
    "5. **嚴格忠實零腦補與規範編號**：\n"
    "   - 嚴禁加入原文未寫的外部神學知識、未明說的推論或擴大原斷言強度；原文明確提出之釋經難題／反問以 kind='question' 記錄並在 question_states 標註狀態。\n"
    "   - claim 編號為 C001、C002...，其他節點（evidence / observation / example / position / question）編號為 N1、N2...；at 只填輸入的 1-based 整數 pos。"
)


def segment_notes_units(pkg: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministically segment a ``notes_source_v1`` package by its ``##`` heading tree."""
    blocks = pkg.get("blocks") or []
    sections = [s for s in (pkg.get("sections") or []) if s.get("block_indices")]
    if not blocks:
        raise ValueError(f"Notes package has zero blocks: {pkg.get('project_id')}")

    units: list[dict[str, Any]] = []
    covered_until = -1

    # Include any leading blocks before the first ## section (if present)
    if sections:
        first_sec_start = sections[0]["block_indices"][0]
        if first_sec_start > 0:
            lead_blocks = blocks[:first_sec_start]
            units.append(
                {
                    "unit_id": "U00",
                    "section_id": "S00",
                    "title": pkg.get("doc_title") or pkg.get("title") or "導言",
                    "passage": pkg.get("bible_verse") or "",
                    "first_block": lead_blocks[0]["block_id"],
                    "last_block": lead_blocks[-1]["block_id"],
                    "block_indices": [0, first_sec_start - 1],
                    "categories": list(dict.fromkeys(b["section_category"] for b in lead_blocks)),
                    "source_pages": [],
                    "char_count": sum(len(b["text"]) for b in lead_blocks),
                }
            )
            covered_until = first_sec_start - 1
    else:
        # Single-unit fallback if a manuscript has no ## headings at all
        return [
            {
                "unit_id": "U01",
                "section_id": "S01",
                "title": pkg.get("doc_title") or pkg.get("title") or pkg.get("project_id") or "",
                "passage": pkg.get("bible_verse") or "",
                "first_block": blocks[0]["block_id"],
                "last_block": blocks[-1]["block_id"],
                "block_indices": [0, len(blocks) - 1],
                "categories": list(dict.fromkeys(b["section_category"] for b in blocks)),
                "source_pages": list(pkg.get("source_pages") or []),
                "char_count": sum(len(b["text"]) for b in blocks),
            }
        ]

    for idx, sec in enumerate(sections, 1):
        start, end = sec["block_indices"]
        if start != covered_until + 1 or end < start:
            raise ValueError(
                f"Non-contiguous section block_indices in {pkg.get('project_id')}: "
                f"{sec['section_id']} ({start}..{end}, expected {covered_until + 1})"
            )
        units.append(
            {
                "unit_id": f"U{idx:02d}",
                "section_id": sec["section_id"],
                "title": sec["title"],
                "passage": pkg.get("bible_verse") or "",
                "first_block": sec["first_block"],
                "last_block": sec["last_block"],
                "block_indices": [start, end],
                "categories": list(sec.get("categories") or []),
                "source_pages": list(sec.get("source_pages") or []),
                "char_count": int(sec.get("char_count") or 0),
            }
        )
        covered_until = end

    if covered_until != len(blocks) - 1:
        raise ValueError(
            f"Incomplete block coverage in {pkg.get('project_id')}: "
            f"covered through {covered_until} of {len(blocks) - 1}"
        )
    return units


def extract_notes_unit(
    pkg: dict[str, Any],
    unit_spec: dict[str, Any],
    gpt_client: Any,
) -> dict[str, Any]:
    """Extract a ``unit_argument_candidate_v1`` graph for one ``notes_manuscript`` unit."""
    start, end = unit_spec["block_indices"]
    unit_blocks = pkg["blocks"][start : end + 1]
    sentences = ns.project_blocks_to_sentences(pkg["project_id"], unit_blocks)

    block_by_id = {b["block_id"]: b for b in unit_blocks}
    model_rows = []
    for pos, row in enumerate(sentences, 1):
        blk = block_by_id[row["paragraph"]]
        item: dict[str, Any] = {
            "pos": pos,
            "block_id": row["paragraph"],
            "block_kind": row["block_kind"],
            "section_category": row["section_category"],
            "heading_path": row["heading_path"],
            "text": row["text"],
        }
        if blk.get("block_kind") == "diagram":
            item["image_url"] = blk.get("image_url")
            item["origin"] = blk.get("origin")
        model_rows.append(item)

    payload = {
        "unit_id": unit_spec["unit_id"],
        "title": unit_spec["title"],
        "passage": unit_spec["passage"],
        "categories": unit_spec["categories"],
        "sentences": model_rows,
    }
    raw = gpt_client.generate_json(
        system_prompt=NOTES_EXTRACT_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        json_schema=NOTES_EXTRACT_SCHEMA,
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
            raise ValueError(f"Out-of-range sentence position in node {nid}: {at}")
        primary_row = sentences[at[0] - 1]
        node_block_ids = list(dict.fromkeys(sentences[pos - 1]["paragraph"] for pos in at))
        node_categories = list(dict.fromkeys(sentences[pos - 1]["section_category"] for pos in at))
        node_obj = {
            "kind": item["kind"],
            "statement": item["statement"].strip(),
            "at": at,
            "block_ids": node_block_ids,
            "section_category": primary_row["section_category"],
            "section_categories": node_categories,
            "heading_path": list(primary_row["heading_path"]),
        }
        nodes[nid] = node_obj
        if item["kind"] == "claim":
            claims[nid] = {
                "source_id": pkg["project_id"],
                "statement": node_obj["statement"],
                "at": at,
                "block_ids": node_block_ids,
                "section_category": node_obj["section_category"],
                "heading_path": node_obj["heading_path"],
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

    source_entry: dict[str, Any] = {
        "source_id": pkg["project_id"],
        "file": pkg["file"],
        "file_sha256": pkg["file_sha256"],
    }
    if pkg.get("source_url"):
        source_entry["source_url"] = pkg["source_url"]
    if unit_spec.get("source_pages"):
        source_entry["source_pages"] = unit_spec["source_pages"]

    return {
        "version": "unit_argument_candidate_v1",
        "source_type": ns.SOURCE_TYPE,
        "has_audio": False,
        "status": "candidate_with_gaps" if raw.get("gaps") else "candidate",
        "title": unit_spec["title"],
        "passage": unit_spec["passage"],
        "sources": [source_entry],
        "sentences": sentences,
        "claims": claims,
        "nodes": nodes,
        "edges": edges,
        "question_states": list(raw.get("question_states") or []),
        "gaps": list(raw.get("gaps") or []),
        "production_writes": 0,
    }


def run_notes_pipeline(
    project_dir: Path,
    out_series_dir: Path,
    *,
    gpt_client: Any = None,
    review_model: str = sup.DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = True,
    only_units: Optional[set[str]] = None,
    skip_review: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Run full notes_manuscript argument pipeline (parse -> segment -> extract -> Fidelity + Round-trip)."""
    pkg = ns.build_notes_source_package(project_dir)
    out_series_dir = Path(out_series_dir)
    out_series_dir.mkdir(parents=True, exist_ok=True)
    _atomic_artifact_write(
        out_series_dir / "notes-source.json",
        json.dumps(pkg, ensure_ascii=False, indent=2).encode("utf-8"),
    )

    units = segment_notes_units(pkg)
    seg_path = out_series_dir / "segmentation.json"
    segmentation = {
        "version": "notes_unit_segmentation_v1",
        "source_type": ns.SOURCE_TYPE,
        "series": pkg["title"],
        "sources": [
            {
                "lecture": "N1",
                "source_id": pkg["project_id"],
                "file": pkg["file"],
                "sha256": pkg["file_sha256"],
                **({"source_url": pkg["source_url"]} if pkg.get("source_url") else {}),
            }
        ],
        "units": units,
    }
    _atomic_artifact_write(seg_path, json.dumps(segmentation, ensure_ascii=False, indent=2).encode("utf-8"))

    gpt = gpt_client or sup._build_gpt_client()
    judge_client = attr_client = None
    if not skip_review:
        judge_client, attr_client = sup._build_review_clients(review_model)
        if wait_on_quota:
            judge_client = sup.QuotaWaitingClient(judge_client)
            attr_client = sup.QuotaWaitingClient(attr_client)

    unit_results: list[dict[str, Any]] = []
    for u in units:
        uid = u["unit_id"]
        if only_units is not None and uid not in only_units:
            continue
        udir = out_series_dir / "units" / uid
        if force and udir.exists():
            shutil.rmtree(udir)
        udir.mkdir(parents=True, exist_ok=True)
        arg_path = udir / "unit-argument.json"
        if not arg_path.exists():
            candidate = extract_notes_unit(pkg, u, gpt)
            _atomic_artifact_write(arg_path, json.dumps(candidate, ensure_ascii=False, indent=2).encode("utf-8"))
        else:
            candidate = json.loads(arg_path.read_text(encoding="utf-8"))

        row_summary: dict[str, Any] = {
            "unit_id": uid,
            "title": u["title"],
            "categories": u["categories"],
            "nodes": len(candidate["nodes"]),
            "claims": len(candidate["claims"]),
            "edges": len(candidate["edges"]),
            "gaps": len(candidate["gaps"]),
        }

        if not skip_review:
            # Fidelity prefilter + independent judge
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
            row_summary.update(
                {
                    "fidelity_faithful": fid_summary.get("faithful"),
                    "fidelity_total": fid_summary.get("total_nodes"),
                    "fidelity_findings": len(fid_summary.get("findings") or []),
                    "clean": clean,
                    "gate_reasons": reasons,
                }
            )

        unit_results.append(row_summary)

    summary = {
        "source_type": ns.SOURCE_TYPE,
        "project_id": pkg["project_id"],
        "out_dir": str(out_series_dir),
        "units": unit_results,
    }
    _atomic_artifact_write(
        out_series_dir / "pipeline_summary.json",
        json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    return summary


def default_notes_out_dir(
    series_slug: str,
    *,
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
) -> Path:
    """Default staged directory directly visible under ``/admin/wang/series``."""
    return Path(data_base_dir) / "unit_argument_series" / series_slug


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run argument-layer pipeline on an exegesis notes manuscript")
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--series-id", help="Staged folder name under DATA_BASE_DIR/unit_argument_series/")
    parser.add_argument("--out-dir", type=Path, help="Explicit output directory (overrides --series-id)")
    parser.add_argument("--data-base-dir", type=Path, default=sup.DEFAULT_DATA_BASE_DIR)
    parser.add_argument("--review-model", default=sup.DEFAULT_REVIEW_MODEL)
    parser.add_argument("--wait-on-quota", action="store_true")
    parser.add_argument("--units", help="Comma-separated unit IDs to run (e.g. U04,U07)")
    parser.add_argument("--skip-review", action="store_true", help="Extract only, skip Fidelity and Round-trip")
    parser.add_argument("--force", action="store_true", help="Clear and re-run targeted unit directories")
    args = parser.parse_args(argv)
    if args.out_dir is not None:
        out_dir = args.out_dir
    elif args.series_id:
        out_dir = default_notes_out_dir(args.series_id, data_base_dir=args.data_base_dir)
    else:
        out_dir = default_notes_out_dir(f"notes-{args.project_dir.name}", data_base_dir=args.data_base_dir)
    only_units = {u.strip() for u in args.units.split(",") if u.strip()} if args.units else None
    res = run_notes_pipeline(
        args.project_dir,
        out_dir,
        review_model=args.review_model,
        wait_on_quota=args.wait_on_quota,
        only_units=only_units,
        skip_review=args.skip_review,
        force=args.force,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
