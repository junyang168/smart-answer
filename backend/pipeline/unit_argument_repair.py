"""Bounded 1-round targeted repair for one-off blocked argument units + cross-series ledger.

When a series completes Phase B and systemic defects have been triaged/fixed, any
remaining blocked unit with isolated one-off medium findings can undergo at most ONE
bounded targeted repair round:

1. Fail-closed cap: refuses if ``repair-r1-receipt.json`` already exists.
2. Immutable archive: moves pre-repair argument and review artifacts into
   ``.repair_r1_before/`` before writing the repaired candidate.
3. Surgical patch: asks the model for minimal patch ops (update/add/remove specific
   nodes or edges) rather than regenerating untouched nodes.
4. Strict validation: checks every ``at`` sentence index, single-lecture Claim rule,
   and edge endpoint integrity.
5. Independent full re-review: runs fresh prefilter, Stage 1 blind reconstruction,
   full Phase B Fidelity + Round-trip verification, and fail-closed PostgreSQL sync.
6. Cross-series ledger: appends every repaired finding to
   ``<series_root>/one_off_repair_ledger.jsonl`` so recurring patterns across series
   can be promoted to systemic code/prompt fixes.
"""
from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Optional

from backend.pipeline import argument_fidelity as fidelity
from backend.pipeline import argument_roundtrip_verify as roundtrip
from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import claim_unit_argument as unit_arg
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline import series_unit_pipeline as sup

LEDGER_FILENAME = "one_off_repair_ledger.jsonl"
DEFAULT_MAX_REPAIR_ROUNDS = 2
RECEIPT_FILENAME = "repair-r1-receipt.json"
ARCHIVE_DIRNAME = ".repair_r1_before"


_CACHED_CODE_SHA: Optional[str] = None


def _current_code_sha() -> str:
    global _CACHED_CODE_SHA
    if _CACHED_CODE_SHA is None:
        try:
            out = subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=Path(__file__).resolve().parents[2],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
            ).strip()
            _CACHED_CODE_SHA = out or "unknown"
        except Exception:  # noqa: BLE001
            _CACHED_CODE_SHA = "unknown"
    return _CACHED_CODE_SHA


def _round_paths(unit_dir: Path, round_num: int) -> tuple[Path, Path, Path]:
    return (
        unit_dir / f"repair-r{round_num}-receipt.json",
        unit_dir / f".repair_r{round_num}_before",
        unit_dir / f"repair-r{round_num}-call",
    )


def _next_repair_round(unit_dir: Path, max_rounds: int) -> Optional[int]:
    for r in range(1, max_rounds + 1):
        receipt_path, _, _ = _round_paths(unit_dir, r)
        if not receipt_path.exists():
            return r
    return None

VALID_KINDS = ("evidence", "observation", "example", "position", "question", "claim")
VALID_ATTRIBUTIONS = ("explicit", "direct_inference", "editorial")

PATCH_SCHEMA = creation.schema(
    "unit_argument_repair_patch",
    {
        "update_nodes": creation.array(
            creation.object_schema(
                {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": list(VALID_KINDS)},
                    "statement": {"type": "string"},
                    "at": creation.array({"type": "integer"}),
                }
            )
        ),
        "add_nodes": creation.array(
            creation.object_schema(
                {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": list(VALID_KINDS)},
                    "statement": {"type": "string"},
                    "at": creation.array({"type": "integer"}),
                }
            )
        ),
        "remove_node_ids": creation.array({"type": "string"}),
        "update_edges": creation.array(
            creation.object_schema(
                {
                    "edge_index": {"type": "integer"},
                    "from_id": {"type": "string"},
                    "to_id": {"type": "string"},
                    "relation": {"type": "string", "enum": list(unit_arg.EDGE_TYPES)},
                    "reason": {"type": "string"},
                    "at": creation.array({"type": "integer"}),
                    "attribution": {"type": "string", "enum": list(VALID_ATTRIBUTIONS)},
                }
            )
        ),
        "add_edges": creation.array(
            creation.object_schema(
                {
                    "from_id": {"type": "string"},
                    "to_id": {"type": "string"},
                    "relation": {"type": "string", "enum": list(unit_arg.EDGE_TYPES)},
                    "reason": {"type": "string"},
                    "at": creation.array({"type": "integer"}),
                    "attribution": {"type": "string", "enum": list(VALID_ATTRIBUTIONS)},
                }
            )
        ),
        "remove_edge_indices": creation.array({"type": "integer"}),
        "notes": {"type": "string"},
    },
)

REPAIR_PROMPT = (
    "你是讲课论证图的定点修补者。输入包含：原始逐句编号的讲道原文（sentences）、当前论证图（nodes 与带 1-based edge_index 的 edges），"
    "以及独立审阅发现的具体问题（fidelity_findings、roundtrip_omissions、roundtrip_distortions）。"
    "请**只针对列出的具体问题**给出最小补丁（update_nodes / add_nodes / remove_node_ids / update_edges / add_edges / remove_edge_indices），"
    "不要改动未报错的正常节点与边。\n"
    "硬性规则：\n"
    "1. 每个节点的 statement 必须完全忠于原文：不编造未说内容、不拔高语气、不把讲员明确否定或反对的词/判断写成中性疑问或正面主张；\n"
    "2. 若审阅指出漏掉承重前提、中间桥接步骤或核心教导，用 add_nodes（取未用过的 N 编号）和 add_edges 补齐并连向所支撑的节点；\n"
    "3. 若审阅指出某条边错连（miswired_support），用 update_edges 或 remove_edge_indices + add_edges 修正端点与 reason；\n"
    "4. 所有 at 必须是输入 sentences 中存在的 1-based 整数句号；kind=\"claim\" 的节点其 at 只能来自同一讲（同一 source_id）；\n"
    "5. 每条边的 from_id 和 to_id 必须存在于修补后的节点集合中且不能自指。"
) + unit_arg.SPEAKER_RULE


def has_high_severity_issues(fid_summary: dict[str, Any], rt_diff: dict[str, Any]) -> bool:
    """Return True if any high-severity omission/distortion or stance_inversion remains."""
    if int(fid_summary.get("total_nodes") or 0) <= 0:
        return True
    omissions = (
        rt_diff.get("core_argument_omissions")
        if isinstance(rt_diff.get("core_argument_omissions"), list)
        else rt_diff.get("omissions") or []
    )
    distortions = (
        rt_diff.get("stance_and_logic_distortions")
        if isinstance(rt_diff.get("stance_and_logic_distortions"), list)
        else rt_diff.get("distortions") or []
    )
    for item in omissions:
        if isinstance(item, dict) and str(item.get("severity") or "").strip().lower() == "high":
            return True
    for item in distortions:
        if isinstance(item, dict):
            sev = str(item.get("severity") or "").strip().lower()
            sub = str(item.get("subtype") or "").strip().lower()
            if sev == "high" or sub == "stance_inversion":
                return True
    return False


def _extract_blocking_findings(
    fid_summary: dict[str, Any],
    rt_diff: dict[str, Any],
) -> dict[str, Any]:
    fid_findings = list(fid_summary.get("findings") or [])
    raw_omissions = (
        rt_diff.get("core_argument_omissions")
        if isinstance(rt_diff.get("core_argument_omissions"), list)
        else rt_diff.get("omissions") or rt_diff.get("missing") or []
    )
    raw_distortions = (
        rt_diff.get("stance_and_logic_distortions")
        if isinstance(rt_diff.get("stance_and_logic_distortions"), list)
        else rt_diff.get("distortions") or []
    )
    omissions = sup._blocking_items(raw_omissions)
    distortions = sup._blocking_items(raw_distortions)
    # Edge case: if core_units_missing > 0 blocked the unit but every listed omission was rated low,
    # include low omissions (or missing original_units) so repair still has actionable targets.
    if not (fid_findings or omissions or distortions):
        metrics = rt_diff.get("summary_metrics") if isinstance(rt_diff, dict) else None
        if isinstance(metrics, dict) and int(metrics.get("core_units_missing") or 0) > 0:
            omissions = [item for item in raw_omissions if isinstance(item, dict)]
            if not omissions and isinstance(rt_diff.get("original_units"), list):
                omissions = [
                    u
                    for u in rt_diff["original_units"]
                    if isinstance(u, dict) and str(u.get("coverage") or "").lower() == "missing"
                ]
    return {
        "fidelity_findings": fid_findings,
        "roundtrip_omissions": omissions,
        "roundtrip_distortions": distortions,
    }


def _request_bytes(ports: Any, content: dict[str, Any]) -> int:
    payload = {
        "model": ports.identity["gpt"]["model"],
        "prompt": REPAIR_PROMPT,
        "schema": PATCH_SCHEMA,
        "input": content,
    }
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _build_repair_request(
    unit_id: str,
    candidate: dict[str, Any],
    findings: dict[str, Any],
    ports: Any,
    *,
    window: int = 15,
) -> dict[str, Any]:
    """Build repair request; if full unit exceeds GPT_BYTES, scope to finding neighborhoods."""
    sentences = candidate["sentences"]
    nodes = candidate["nodes"]
    edges = candidate["edges"]

    sentence_lines = [
        [i, row["source_id"], row["paragraph"], row["text"]]
        for i, row in enumerate(sentences, 1)
    ]
    indexed_edges = [{"edge_index": i, **edge} for i, edge in enumerate(edges, 1)]
    full_req = {
        "unit_id": unit_id,
        "sentences": sentence_lines,
        "nodes": nodes,
        "edges": indexed_edges,
        "fidelity_findings": findings["fidelity_findings"],
        "roundtrip_omissions": findings["roundtrip_omissions"],
        "roundtrip_distortions": findings["roundtrip_distortions"],
    }
    if _request_bytes(ports, full_req) <= creation.f.GPT_BYTES - 2048:
        return full_req

    # Identify referenced node IDs, edge indices, and paragraph IDs from all findings
    target_nodes: set[str] = set()
    target_edge_indices: set[int] = set()
    target_paragraphs: set[str] = set()

    for f in findings["fidelity_findings"]:
        if f.get("id") in nodes:
            target_nodes.add(f["id"])

    blob = json.dumps(findings, ensure_ascii=False)
    for m in re.findall(r"\b([CNQ]\d+)\b", blob):
        if m in nodes:
            target_nodes.add(m)
    for m in re.findall(r"\bE(\d+)\b", blob):
        idx = int(m)
        if 1 <= idx <= len(edges):
            target_edge_indices.add(idx)
    for m in re.findall(r"S\d{4}", blob):
        target_paragraphs.add(m)

    # Expand 1-hop edges connected to target nodes/edges
    for idx, edge in enumerate(edges, 1):
        if idx in target_edge_indices or edge["from_id"] in target_nodes or edge["to_id"] in target_nodes:
            target_edge_indices.add(idx)
            target_nodes.add(edge["from_id"])
            target_nodes.add(edge["to_id"])

    # Collect target sentence positions from paragraphs, nodes, and edges
    seed_positions: set[int] = set()
    for i, row in enumerate(sentences, 1):
        if str(row.get("paragraph") or "") in target_paragraphs:
            seed_positions.add(i)
    for nid in target_nodes:
        seed_positions.update(nodes[nid].get("at") or [])
    for idx in target_edge_indices:
        seed_positions.update(edges[idx - 1].get("at") or [])

    # Fallback if findings had no explicit refs: take first & last slices
    if not seed_positions:
        seed_positions = set(range(1, min(len(sentences), 40) + 1))

    # Iteratively shrink window if needed to fit comfortably under GPT_BYTES
    for cur_window in (window, 8, 3, 0):
        keep_pos: set[int] = set()
        for pos in seed_positions:
            lo = max(1, pos - cur_window)
            hi = min(len(sentences), pos + cur_window)
            keep_pos.update(range(lo, hi + 1))

        scoped_nodes = {
            nid: node
            for nid, node in nodes.items()
            if nid in target_nodes or any(p in keep_pos for p in (node.get("at") or []))
        }
        scoped_edges = [
            {"edge_index": idx, **edge}
            for idx, edge in enumerate(edges, 1)
            if idx in target_edge_indices
            or (edge["from_id"] in scoped_nodes and edge["to_id"] in scoped_nodes)
        ]
        scoped_sentences = [
            [i, sentences[i - 1]["source_id"], sentences[i - 1]["paragraph"], sentences[i - 1]["text"]]
            for i in sorted(keep_pos)
        ]
        scoped_req = {
            "unit_id": unit_id,
            "scoped_neighborhood": True,
            "existing_node_ids": sorted(nodes.keys()),
            "sentences": scoped_sentences,
            "nodes": scoped_nodes,
            "edges": scoped_edges,
            "fidelity_findings": findings["fidelity_findings"],
            "roundtrip_omissions": findings["roundtrip_omissions"],
            "roundtrip_distortions": findings["roundtrip_distortions"],
        }
        if _request_bytes(ports, scoped_req) <= creation.f.GPT_BYTES - 2048:
            return scoped_req

    return scoped_req


def apply_patch(candidate: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Deterministically apply a validated patch to a unit-argument candidate."""
    updated = deepcopy(candidate)
    sentences = updated["sentences"]
    n_sentences = len(sentences)
    nodes: dict[str, dict[str, Any]] = updated["nodes"]
    claims: dict[str, dict[str, Any]] = updated.get("claims") or {}
    edges: list[dict[str, Any]] = list(updated["edges"])

    removed_nodes = set(patch.get("remove_node_ids") or [])
    for nid in removed_nodes:
        nodes.pop(nid, None)
        claims.pop(nid, None)

    for item in patch.get("update_nodes") or []:
        nid = item["id"]
        if nid not in nodes:
            raise ValueError(f"update_nodes references unknown node {nid}")
        stmt = item["statement"].strip()
        if not stmt:
            raise ValueError(f"empty statement for updated node {nid}")
        unit_arg.check_positions(item["at"], n_sentences)
        if item["kind"] == "claim" and len({sentences[i - 1]["source_id"] for i in item["at"]}) != 1:
            raise ValueError(f"Claim {nid} spans multiple lecture identities")
        nodes[nid] = {"kind": item["kind"], "statement": stmt, "at": list(item["at"])}
        if nid in claims:
            claims[nid]["statement"] = stmt
            claims[nid]["at"] = list(item["at"])

    for item in patch.get("add_nodes") or []:
        nid = item["id"].strip()
        if not nid or nid in nodes:
            raise ValueError(f"invalid or duplicate added node id {nid!r}")
        stmt = item["statement"].strip()
        if not stmt:
            raise ValueError(f"empty statement for added node {nid}")
        unit_arg.check_positions(item["at"], n_sentences)
        if item["kind"] == "claim" and len({sentences[i - 1]["source_id"] for i in item["at"]}) != 1:
            raise ValueError(f"Claim {nid} spans multiple lecture identities")
        nodes[nid] = {"kind": item["kind"], "statement": stmt, "at": list(item["at"])}

    # Apply edge updates & removals using original 1-based edge indices
    remove_edge_idx = set(patch.get("remove_edge_indices") or [])
    updates_by_idx: dict[int, dict[str, Any]] = {}
    for item in patch.get("update_edges") or []:
        idx = int(item["edge_index"])
        if idx < 1 or idx > len(edges):
            raise ValueError(f"update_edges index out of range: {idx}")
        updates_by_idx[idx] = {
            "from_id": item["from_id"],
            "to_id": item["to_id"],
            "relation": item["relation"],
            "reason": item["reason"].strip(),
            "at": list(item["at"]),
            "attribution": item["attribution"],
        }

    new_edges: list[dict[str, Any]] = []
    for idx, edge in enumerate(edges, 1):
        if idx in remove_edge_idx:
            continue
        cur = updates_by_idx.get(idx, edge)
        if cur["from_id"] in removed_nodes or cur["to_id"] in removed_nodes:
            continue
        new_edges.append(cur)

    for item in patch.get("add_edges") or []:
        new_edges.append(
            {
                "from_id": item["from_id"],
                "to_id": item["to_id"],
                "relation": item["relation"],
                "reason": item["reason"].strip(),
                "at": list(item["at"]),
                "attribution": item["attribution"],
            }
        )

    # Validate all final edges
    for edge in new_edges:
        if edge["from_id"] not in nodes:
            raise ValueError(f"edge from_id not in nodes: {edge['from_id']}")
        if edge["to_id"] not in nodes:
            raise ValueError(f"edge to_id not in nodes: {edge['to_id']}")
        if edge["from_id"] == edge["to_id"]:
            raise ValueError(f"self-loop edge on {edge['from_id']}")
        if edge["relation"] not in unit_arg.EDGE_TYPES:
            raise ValueError(f"invalid edge relation: {edge['relation']}")
        if edge["attribution"] not in VALID_ATTRIBUTIONS:
            raise ValueError(f"invalid edge attribution: {edge['attribution']}")
        if not edge["reason"]:
            raise ValueError(f"empty edge reason on {edge['from_id']} -> {edge['to_id']}")
        unit_arg.check_positions(edge["at"], n_sentences)

    updated["nodes"] = nodes
    updated["claims"] = claims
    updated["edges"] = new_edges
    updated["question_states"] = [
        qs for qs in (updated.get("question_states") or []) if qs.get("question_id") in nodes
    ]
    return updated


def _archive_pre_repair(unit_dir: Path, round_num: int = 1) -> Path:
    _, archive_dir, _ = _round_paths(unit_dir, round_num)
    if archive_dir.exists():
        raise RuntimeError(f"Pre-repair archive already exists at {archive_dir}; round {round_num} already used")
    archive_dir.mkdir(parents=True, exist_ok=False)
    to_move = [
        "unit-argument.json",
        "unit-argument-reading.json",
        "unit-argument-receipt.json",
        "unit-argument.md",
        "fidelity_summary.json",
        "fidelity",
        "roundtrip_diff.json",
        "roundtrip_attribution.json",
        "roundtrip",
    ]
    for name in to_move:
        src = unit_dir / name
        if src.exists():
            shutil.move(str(src), str(archive_dir / name))
    return archive_dir


def append_repair_ledger(ledger_path: Path, entry: dict[str, Any]) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def summarize_repair_ledger(ledger_path: Path) -> dict[str, Any]:
    """Summarize repaired one-off findings across series to detect emerging systemic issues."""
    if not ledger_path.exists():
        return {"total_repairs": 0, "passed_after_repair": 0, "recurring_cross_series": []}
    entries = [
        json.loads(line)
        for line in ledger_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pattern_series: dict[str, set[str]] = defaultdict(set)
    pattern_examples: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for e in entries:
        sid = e.get("series_id", "")
        uid = e.get("unit_id", "")
        findings = e.get("findings_addressed") or {}
        for f in findings.get("fidelity_findings") or []:
            key = f"fidelity:{f.get('verdict')}:{f.get('kind')}"
            pattern_series[key].add(sid)
            pattern_examples[key].append({"series_id": sid, "unit_id": uid, "detail": str(f.get("detail", ""))[:180]})
        for o in findings.get("roundtrip_omissions") or []:
            key = f"rt_omission:{o.get('category')}"
            pattern_series[key].add(sid)
            pattern_examples[key].append({"series_id": sid, "unit_id": uid, "detail": str(o.get("explanation", ""))[:180]})
        for d in findings.get("roundtrip_distortions") or []:
            key = f"rt_distortion:{d.get('subtype')}"
            pattern_series[key].add(sid)
            pattern_examples[key].append({"series_id": sid, "unit_id": uid, "detail": str(d.get("explanation", ""))[:180]})

    recurring = [
        {
            "pattern": key,
            "series_count": len(sids),
            "series_ids": sorted(sids),
            "total_occurrences": len(pattern_examples[key]),
            "examples": pattern_examples[key][:5],
        }
        for key, sids in sorted(pattern_series.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        if len(sids) >= 2
    ]
    return {
        "total_repairs": len(entries),
        "passed_after_repair": sum(1 for e in entries if e.get("post_repair_clean")),
        "recurring_cross_series": recurring,
    }


def repair_unit_once(
    series_id: str,
    unit_id: str,
    *,
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
    gpt_client: Any = None,
    review_model: str = sup.DEFAULT_REVIEW_MODEL,
    auto_load: bool = True,
    skip_review: bool = False,
    max_rounds: int = DEFAULT_MAX_REPAIR_ROUNDS,
) -> dict[str, Any]:
    """Run one bounded targeted repair round (up to ``max_rounds``), then independently re-review."""
    series_root = Path(data_base_dir) / "unit_argument_series"
    series_dir = series_root / series_id
    unit_dir = series_dir / "units" / unit_id
    round_num = _next_repair_round(unit_dir, max_rounds)
    if round_num is None:
        raise RuntimeError(f"{series_id}/{unit_id} already used its {max_rounds} bounded repair rounds")
    receipt_path, _, call_dir = _round_paths(unit_dir, round_num)

    arg_path = unit_dir / "unit-argument.json"
    fid_path = unit_dir / "fidelity_summary.json"
    rt_path = unit_dir / "roundtrip_diff.json"
    if not (arg_path.exists() and fid_path.exists() and rt_path.exists()):
        raise FileNotFoundError(f"{series_id}/{unit_id} missing unit-argument/fidelity/roundtrip artifacts")

    candidate = json.loads(arg_path.read_text(encoding="utf-8"))
    fid_summary = json.loads(fid_path.read_text(encoding="utf-8"))
    rt_diff = json.loads(rt_path.read_text(encoding="utf-8"))

    clean_before, gate_reasons_before = sup.unit_is_clean(fid_summary, rt_diff)
    if clean_before:
        return {"unit_id": unit_id, "status": "already_clean", "gate_reasons": []}

    findings = _extract_blocking_findings(fid_summary, rt_diff)
    if not (
        findings["fidelity_findings"]
        or findings["roundtrip_omissions"]
        or findings["roundtrip_distortions"]
    ):
        raise ValueError(
            f"{series_id}/{unit_id} is blocked ({gate_reasons_before}) but no actionable findings were extracted"
        )
    before_sha = artifacts.digest(candidate)

    unit_gpt = gpt_client or sup._build_gpt_client()
    ports = artifacts.Models(unit_gpt, unit_dir)
    request_content = _build_repair_request(unit_id, candidate, findings, ports)
    patch = creation.call(
        call_dir,
        ports,
        "unit_argument_targeted_repair",
        request_content,
        PATCH_SCHEMA,
        REPAIR_PROMPT,
        lambda: None,
    )

    repaired = apply_patch(candidate, patch)
    after_sha = artifacts.digest(repaired)

    # Archive immutable pre-repair artifacts BEFORE overwriting
    _archive_pre_repair(unit_dir, round_num)

    artifacts.save(unit_dir / "unit-argument.json", repaired)
    artifacts.save(unit_dir / "unit-argument-reading.json", unit_arg.blind_reading(repaired))
    arg_receipt = {
        "candidate_sha256": after_sha,
        "nodes": len(repaired["nodes"]),
        "edges": len(repaired["edges"]),
        "claims": sum(n["kind"] == "claim" for n in repaired["nodes"].values()),
        "sentences_read": len(repaired["sentences"]),
        "groups_read": len({r["group"] for r in (repaired.get("group_runs") or [])}),
        "status": repaired.get("status", "candidate"),
        "repaired_from_sha256": before_sha,
    }
    artifacts.save(unit_dir / "unit-argument-receipt.json", arg_receipt)
    (unit_dir / "unit-argument.md").write_text(unit_arg.render(repaired, arg_receipt), encoding="utf-8")

    repair_receipt = {
        "version": f"unit_argument_repair_r{round_num}_v1",
        "round": round_num,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "series_id": series_id,
        "unit_id": unit_id,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "gate_reasons_before": gate_reasons_before,
        "findings_addressed": findings,
        "patch": patch,
    }
    artifacts.save(receipt_path, repair_receipt)

    post_clean = False
    post_reasons: list[str] = []
    db_sync_status: Optional[str] = None

    if not skip_review:
        # Fresh prefilter + Stage 1 blind reconstruction + independent Phase B + fail-closed DB load
        fid_dir = unit_dir / "fidelity"
        rows = fidelity.records(repaired)
        risk = fidelity.prefilter(rows, fid_dir, ports)
        pre = fidelity.prefilter_report(rows, risk, candidate=repaired)
        pre["usage"] = fidelity.usage(fid_dir)
        fid_dir.mkdir(parents=True, exist_ok=True)
        (fid_dir / "prefilter.json").write_text(json.dumps(pre, ensure_ascii=False, indent=1), encoding="utf-8")

        roundtrip.run_verification(
            unit_dir / "unit-argument.json",
            unit_dir / "roundtrip",
            stage1_only=True,
            reuse_stage1=False,
            reconstructor_client=unit_gpt,
        )

        phase_b = sup.run_phase_b(
            series_id,
            data_base_dir=data_base_dir,
            unit_ids=[unit_id],
            workers=1,
            review_model=review_model,
            wait_on_quota=True,
            auto_load=auto_load,
        )
        unit_res = (phase_b.get("units") or [{}])[0]
        post_clean = bool(unit_res.get("clean"))
        db_sync = unit_res.get("db_sync") or {}
        db_sync_status = db_sync.get("status")
        post_reasons = list(db_sync.get("reasons") or [])

        # Owner standing policy (#986): after exhausting max_rounds (2) with zero high-severity
        # issues, auto-load rather than looping endlessly, while still logging to the ledger.
        if (not post_clean) and auto_load and round_num >= max_rounds:
            post_fid = json.loads((unit_dir / "fidelity_summary.json").read_text(encoding="utf-8"))
            post_rt = json.loads((unit_dir / "roundtrip_diff.json").read_text(encoding="utf-8"))
            if not has_high_severity_issues(post_fid, post_rt):
                from dotenv import load_dotenv
                from backend.pipeline import argument_review, unit_argument_load as loader

                load_dotenv(".env")
                with argument_review.connect() as conn:
                    loader.load_series(
                        conn,
                        series_id,
                        data_base_dir=data_base_dir,
                        allow_unapproved=True,
                        unit_ids=[unit_id],
                    )
                    conn.commit()
                db_sync_status = "loaded_after_max_rounds_no_high"
                sup.maybe_auto_enqueue_slides(series_id, data_base_dir=data_base_dir)

    ledger_entry = {
        "timestamp": repair_receipt["timestamp"],
        "code_sha": _current_code_sha(),
        "round": round_num,
        "series_id": series_id,
        "unit_id": unit_id,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "gate_reasons_before": gate_reasons_before,
        "findings_addressed": findings,
        "patch_notes": patch.get("notes", ""),
        "post_repair_clean": post_clean,
        "post_repair_gate_reasons": post_reasons,
        "db_sync_status": db_sync_status,
    }
    append_repair_ledger(series_root / LEDGER_FILENAME, ledger_entry)

    return {
        "unit_id": unit_id,
        "status": "repaired_clean" if post_clean else "repaired_still_blocked",
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "post_repair_clean": post_clean,
        "post_repair_gate_reasons": post_reasons,
        "db_sync_status": db_sync_status,
        "patch_notes": patch.get("notes", ""),
    }


def _resume_unreviewed_units(
    series_id: str,
    unreviewed_unit_ids: list[str],
    *,
    data_base_dir: Path,
    review_model: str,
    auto_load: bool,
) -> list[str]:
    """Resume Phase B review for interrupted units that already have unit-argument.json on disk."""
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    resumed: list[str] = []
    for uid in unreviewed_unit_ids:
        unit_dir = series_dir / "units" / uid
        arg_path = unit_dir / "unit-argument.json"
        if not arg_path.exists():
            continue
        candidate = json.loads(arg_path.read_text(encoding="utf-8"))
        unit_gpt = sup._build_gpt_client()
        fid_dir = unit_dir / "fidelity"
        if not (fid_dir / "prefilter.json").exists():
            ports = artifacts.Models(unit_gpt, unit_dir)
            rows = fidelity.records(candidate)
            risk = fidelity.prefilter(rows, fid_dir, ports)
            pre = fidelity.prefilter_report(rows, risk, candidate=candidate)
            pre["usage"] = fidelity.usage(fid_dir)
            fid_dir.mkdir(parents=True, exist_ok=True)
            (fid_dir / "prefilter.json").write_text(
                json.dumps(pre, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        rt_dir = unit_dir / "roundtrip"
        if not (rt_dir / "03_stage1_reconstruction.json").exists():
            roundtrip.run_verification(
                arg_path,
                rt_dir,
                stage1_only=True,
                reuse_stage1=False,
                reconstructor_client=unit_gpt,
            )
        sup.run_phase_b(
            series_id,
            data_base_dir=data_base_dir,
            unit_ids=[uid],
            workers=1,
            review_model=review_model,
            wait_on_quota=True,
            auto_load=auto_load,
        )
        resumed.append(uid)
    return resumed


def repair_series_blocked(
    series_id: str,
    *,
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
    unit_ids: Optional[list[str]] = None,
    review_model: str = sup.DEFAULT_REVIEW_MODEL,
    auto_load: bool = True,
    max_rounds: int = DEFAULT_MAX_REPAIR_ROUNDS,
) -> dict[str, Any]:
    """Run up to ``max_rounds`` bounded targeted repair rounds on blocked units of a series."""
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    resumed_unreviewed: list[str] = []
    if unit_ids:
        targets = list(unit_ids)
    else:
        triage = sup.series_review_triage(series_id, data_base_dir=data_base_dir, write_report=True)
        unreviewed = list(triage.get("unreviewed_units") or [])
        if unreviewed:
            resumed_unreviewed = _resume_unreviewed_units(
                series_id,
                unreviewed,
                data_base_dir=data_base_dir,
                review_model=review_model,
                auto_load=auto_load,
            )
            if resumed_unreviewed:
                triage = sup.series_review_triage(series_id, data_base_dir=data_base_dir, write_report=True)
        targets = [b["unit_id"] for b in triage.get("blocked_units") or []]

    results = []
    for uid in targets:
        unit_dir = series_dir / "units" / uid
        last_res: Optional[dict[str, Any]] = None
        while True:
            nxt = _next_repair_round(unit_dir, max_rounds)
            if nxt is None:
                if last_res is None:
                    last_res = {"unit_id": uid, "status": "skipped_max_rounds_used"}
                break
            last_res = repair_unit_once(
                series_id,
                uid,
                data_base_dir=data_base_dir,
                review_model=review_model,
                auto_load=auto_load,
                max_rounds=max_rounds,
            )
            if last_res.get("post_repair_clean") or last_res.get("status") == "already_clean":
                break
        results.append(last_res)

    triage_after = sup.series_review_triage(series_id, data_base_dir=data_base_dir, write_report=True)
    slides_auto_enqueue = (
        sup.maybe_auto_enqueue_slides(series_id, data_base_dir=data_base_dir)
        if auto_load
        else None
    )
    ledger_summary = summarize_repair_ledger(Path(data_base_dir) / "unit_argument_series" / LEDGER_FILENAME)
    return {
        "phase": "repair",
        "series_id": series_id,
        "resumed_unreviewed": resumed_unreviewed,
        "results": results,
        "ready_for_db_count": triage_after.get("ready_for_db_count"),
        "blocked_count": triage_after.get("blocked_count"),
        **({"slides_auto_enqueue": slides_auto_enqueue} if slides_auto_enqueue is not None else {}),
        "ledger_summary": ledger_summary,
    }
