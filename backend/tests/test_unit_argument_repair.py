"""Tests for bounded 1-round targeted unit argument repair and cross-series ledger."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from backend.pipeline import unit_argument_repair as repair


def _sample_candidate() -> dict:
    return {
        "version": "unit_argument_candidate_v1",
        "status": "candidate",
        "unit_plan_sha256": "abc123",
        "sources": [{"source_id": "L1"}],
        "sentences": [
            {"source_id": "L1", "paragraph": "S0001", "time": "00:01", "sentence_id": "S0001#001", "text": "可是呢，還有一半。"},
            {"source_id": "L1", "paragraph": "S0002", "time": "00:05", "sentence_id": "S0002#001", "text": "可是什麼？還不夠。"},
            {"source_id": "L1", "paragraph": "S0003", "time": "00:10", "sentence_id": "S0003#001", "text": "所以必須加上復活。"},
        ],
        "group_runs": [{"first": 1, "group": "g1", "question": "夠了嗎？"}],
        "claims": {
            "C001": {"statement": "只有死還不夠，必須加上復活。", "at": [3]},
        },
        "nodes": {
            "C001": {"kind": "claim", "statement": "只有死還不夠，必須加上復活。", "at": [3]},
            "N1": {"kind": "question", "statement": "是否已經足夠？", "at": [1, 2]},
        },
        "edges": [
            {
                "from_id": "N1",
                "to_id": "C001",
                "relation": "contextualizes",
                "reason": "引出結論",
                "at": [1, 2, 3],
                "attribution": "explicit",
            }
        ],
        "question_states": [],
        "gaps": [],
        "production_writes": 0,
    }


def test_apply_patch_updates_node_and_preserves_untouched_nodes():
    cand = _sample_candidate()
    patch = {
        "update_nodes": [
            {"id": "N1", "kind": "observation", "statement": "只有這一半還不夠。", "at": [1, 2]},
        ],
        "add_nodes": [],
        "remove_node_ids": [],
        "update_edges": [],
        "add_edges": [],
        "remove_edge_indices": [],
        "notes": "Fix N1 from neutral question to explicit negation",
    }
    repaired = repair.apply_patch(cand, patch)
    assert repaired["nodes"]["N1"]["kind"] == "observation"
    assert repaired["nodes"]["N1"]["statement"] == "只有這一半還不夠。"
    assert repaired["nodes"]["C001"] == cand["nodes"]["C001"]
    assert repaired["edges"] == cand["edges"]


def test_apply_patch_rejects_invalid_position_and_broken_edge():
    cand = _sample_candidate()
    bad_pos = {
        "update_nodes": [{"id": "N1", "kind": "observation", "statement": "還不夠", "at": [99]}],
        "add_nodes": [],
        "remove_node_ids": [],
        "update_edges": [],
        "add_edges": [],
        "remove_edge_indices": [],
        "notes": "",
    }
    with pytest.raises(ValueError, match="invalid unit evidence positions"):
        repair.apply_patch(cand, bad_pos)

    bad_edge = {
        "update_nodes": [],
        "add_nodes": [],
        "remove_node_ids": [],
        "update_edges": [],
        "add_edges": [
            {"from_id": "MISSING", "to_id": "C001", "relation": "supports", "reason": "x", "at": [1], "attribution": "explicit"}
        ],
        "remove_edge_indices": [],
        "notes": "",
    }
    with pytest.raises(ValueError, match="edge from_id not in nodes"):
        repair.apply_patch(cand, bad_edge)


def test_repair_unit_once_archives_caps_at_one_round_and_logs_ledger(tmp_path, monkeypatch):
    series_id = "test-series-1"
    unit_dir = tmp_path / "unit_argument_series" / series_id / "units" / "U03"
    unit_dir.mkdir(parents=True)

    cand = _sample_candidate()
    (unit_dir / "unit-argument.json").write_text(json.dumps(cand, ensure_ascii=False), encoding="utf-8")
    (unit_dir / "fidelity_summary.json").write_text(
        json.dumps(
            {
                "total_nodes": 2,
                "faithful": 1,
                "changed": 1,
                "added": 0,
                "findings": [
                    {"id": "N1", "kind": "Question", "verdict": "changed", "detail": "把明確否定寫成中性疑問"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (unit_dir / "roundtrip_diff.json").write_text(json.dumps({"omissions": [], "distortions": []}), encoding="utf-8")

    fake_patch = {
        "update_nodes": [{"id": "N1", "kind": "observation", "statement": "只有這一半還不夠。", "at": [1, 2]}],
        "add_nodes": [],
        "remove_node_ids": [],
        "update_edges": [],
        "add_edges": [],
        "remove_edge_indices": [],
        "notes": "Fixed N1",
    }
    from types import SimpleNamespace

    monkeypatch.setattr(repair.creation, "call", lambda *args, **kwargs: fake_patch)
    monkeypatch.setattr(
        repair.sup,
        "_build_gpt_client",
        lambda: SimpleNamespace(backend="codex_subscription", model="gpt-5.4", reasoning_effort="medium"),
    )

    res = repair.repair_unit_once(series_id, "U03", data_base_dir=tmp_path, skip_review=True, max_rounds=1)
    assert res["before_sha256"] != res["after_sha256"]
    assert (unit_dir / repair.ARCHIVE_DIRNAME / "unit-argument.json").exists()
    assert (unit_dir / repair.ARCHIVE_DIRNAME / "fidelity_summary.json").exists()
    assert (unit_dir / repair.RECEIPT_FILENAME).exists()

    # Second call MUST be refused when max_rounds=1
    with pytest.raises(RuntimeError, match="already used its 1 bounded repair rounds"):
        repair.repair_unit_once(series_id, "U03", data_base_dir=tmp_path, skip_review=True, max_rounds=1)

    # With default max_rounds=2, round 2 is allowed once, then round 3 is refused
    (unit_dir / "fidelity_summary.json").write_text(
        json.dumps(
            {
                "total_nodes": 2,
                "faithful": 1,
                "changed": 1,
                "added": 0,
                "findings": [{"id": "N1", "kind": "Observation", "verdict": "changed", "detail": "小瑕疵"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (unit_dir / "roundtrip_diff.json").write_text(json.dumps({"core_argument_omissions": [], "stance_and_logic_distortions": []}), encoding="utf-8")
    res2 = repair.repair_unit_once(series_id, "U03", data_base_dir=tmp_path, skip_review=True, max_rounds=2)
    assert (unit_dir / "repair-r2-receipt.json").exists()
    assert (unit_dir / ".repair_r2_before" / "unit-argument.json").exists()
    with pytest.raises(RuntimeError, match="already used its 2 bounded repair rounds"):
        repair.repair_unit_once(series_id, "U03", data_base_dir=tmp_path, skip_review=True, max_rounds=2)

    # Ledger recorded and cross-series recurrence detection works
    ledger_path = tmp_path / "unit_argument_series" / repair.LEDGER_FILENAME
    assert ledger_path.exists()
    repair.append_repair_ledger(
        ledger_path,
        {
            "series_id": "test-series-2",
            "unit_id": "U07",
            "post_repair_clean": True,
            "findings_addressed": {
                "fidelity_findings": [{"id": "N5", "kind": "Question", "verdict": "changed", "detail": "同樣把否定寫成疑問"}],
                "roundtrip_omissions": [],
                "roundtrip_distortions": [],
            },
        },
    )
    summary = repair.summarize_repair_ledger(ledger_path)
    assert summary["total_repairs"] == 3
    assert len(summary["recurring_cross_series"]) == 1
    assert summary["recurring_cross_series"][0]["pattern"] == "fidelity:changed:Question"
    assert summary["recurring_cross_series"][0]["series_count"] == 2


def test_extract_blocking_findings_reads_core_argument_omissions_and_stance_distortions():
    fid = {"total_nodes": 5, "faithful": 5, "changed": 0, "added": 0, "findings": []}
    rt = {
        "summary_metrics": {"core_units_missing": 0},
        "core_argument_omissions": [
            {"omission_id": "O1", "severity": "medium", "category": "missing_premise", "explanation": "missing X"},
            {"omission_id": "O2", "severity": "low", "category": "minor", "explanation": "ignored"},
        ],
        "stance_and_logic_distortions": [
            {"distortion_id": "D1", "severity": "medium", "subtype": "miswired_support", "explanation": "bad E5"},
        ],
    }
    got = repair._extract_blocking_findings(fid, rt)
    assert len(got["roundtrip_omissions"]) == 1
    assert got["roundtrip_omissions"][0]["omission_id"] == "O1"
    assert len(got["roundtrip_distortions"]) == 1
    assert got["roundtrip_distortions"][0]["distortion_id"] == "D1"


def test_build_repair_request_scopes_large_unit_under_payload_limit(monkeypatch):
    from types import SimpleNamespace

    cand = _sample_candidate()
    # Inflate candidate with 60 long sentences so full payload exceeds a tight GPT_BYTES
    cand["sentences"] = [
        {"source_id": "L1", "paragraph": f"S{i:04d}", "time": "00:01", "sentence_id": f"S{i:04d}#001", "text": "長句子內容" * 40}
        for i in range(1, 61)
    ]
    findings = {
        "fidelity_findings": [{"id": "N1", "kind": "Question", "verdict": "changed", "detail": "S0001 N1"}],
        "roundtrip_omissions": [],
        "roundtrip_distortions": [],
    }
    fake_ports = SimpleNamespace(identity={"gpt": {"model": "gpt-5.4"}})
    monkeypatch.setattr(repair.creation.f, "GPT_BYTES", 22000)
    req = repair._build_repair_request("U99", cand, findings, fake_ports)
    assert req.get("scoped_neighborhood") is True
    assert len(req["sentences"]) < len(cand["sentences"])
    assert "N1" in req["nodes"]
    assert "existing_node_ids" in req


def test_maybe_auto_enqueue_slides_enqueues_only_when_not_approved_and_ready(tmp_path, monkeypatch):
    from backend.pipeline import series_slides_automatic as ssa
    from backend.pipeline import series_unit_pipeline as sup

    calls = []
    monkeypatch.setattr(ssa, "series_slides_status", lambda data, sid: {"status": "not_approved"})
    monkeypatch.setattr(
        ssa,
        "approve_and_enqueue",
        lambda data, sid, **kw: calls.append((sid, kw)) or {"status": "queued"},
    )
    res = sup.maybe_auto_enqueue_slides("s1", data_base_dir=tmp_path)
    assert res == {"status": "enqueued", "slides_status": "queued"}
    assert len(calls) == 1 and calls[0][1]["approved_by"] == "auto_all_units_loaded"

    # Already queued -> no duplicate enqueue
    monkeypatch.setattr(ssa, "series_slides_status", lambda data, sid: {"status": "queued"})
    res2 = sup.maybe_auto_enqueue_slides("s1", data_base_dir=tmp_path)
    assert res2 == {"status": "already_queued"}
    assert len(calls) == 1


def test_has_high_severity_issues_gates_post_r2_auto_load():
    ok_fid = {"total_nodes": 10, "faithful": 9, "changed": 1, "added": 0, "findings": [{"id": "C1"}]}
    med_rt = {
        "core_argument_omissions": [{"severity": "medium", "category": "missing_logical_bridge"}],
        "stance_and_logic_distortions": [{"severity": "medium", "subtype": "miswired_support"}],
    }
    assert repair.has_high_severity_issues(ok_fid, med_rt) is False

    high_rt = {
        "core_argument_omissions": [{"severity": "high", "category": "missing_premise"}],
        "stance_and_logic_distortions": [],
    }
    assert repair.has_high_severity_issues(ok_fid, high_rt) is True

    inv_rt = {
        "core_argument_omissions": [],
        "stance_and_logic_distortions": [{"severity": "medium", "subtype": "stance_inversion"}],
    }
    assert repair.has_high_severity_issues(ok_fid, inv_rt) is True


def test_extract_blocking_findings_falls_back_to_low_omissions_when_core_units_missing():
    fid = {"total_nodes": 10, "faithful": 10, "changed": 0, "added": 0, "findings": []}
    rt = {
        "summary_metrics": {"core_units_missing": 1},
        "core_argument_omissions": [
            {"omission_id": "O1", "severity": "low", "category": "minor_detail", "explanation": "missing low item"}
        ],
        "stance_and_logic_distortions": [],
    }
    got = repair._extract_blocking_findings(fid, rt)
    assert len(got["roundtrip_omissions"]) == 1
    assert got["roundtrip_omissions"][0]["omission_id"] == "O1"
