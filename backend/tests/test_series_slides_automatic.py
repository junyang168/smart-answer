"""Eval & regression tests for #980: human-approved series-to-slides queue and unit_mode orchestrator."""
from __future__ import annotations

import fcntl
import json
from pathlib import Path

import pytest

from backend.pipeline import series_slides_automatic as auto
from backend.pipeline import series_unit_slides_orchestrator as orch


def _make_series(data_dir: Path, series_id: str, unit_ids: list[str]) -> Path:
    sdir = data_dir / "unit_argument_series" / series_id
    (sdir / "units").mkdir(parents=True, exist_ok=True)
    seg = {
        "series": f"測試系列 {series_id}",
        "sources": [{"lecture": "L1", "source_id": "rec-1"}],
        "units": [
            {"unit_id": uid, "title": f"單元 {uid}", "passage": "馬太福音26:1-5", "ranges": ["L1-1"]}
            for uid in unit_ids
        ],
    }
    (sdir / "segmentation.json").write_text(json.dumps(seg, ensure_ascii=False), encoding="utf-8")
    for uid in unit_ids:
        udir = sdir / "units" / uid
        udir.mkdir(parents=True, exist_ok=True)
        (udir / "unit-argument.json").write_text(
            json.dumps({"unit_id": uid, "sources": [{"source_id": "rec-1"}], "nodes": [], "edges": []}, ensure_ascii=False),
            encoding="utf-8",
        )
    return sdir


def test_k1_unready_series_rejected_fail_closed(tmp_path):
    """C1 / K1: approving a series with unready/unloaded units raises SeriesNotReadyError and writes no queue."""
    data = tmp_path / "data"
    _make_series(data, "s-incomplete", ["U01", "U02", "U03"])
    with pytest.raises(auto.SeriesNotReadyError, match="U03"):
        auto.approve_and_enqueue(
            data,
            "s-incomplete",
            approved_by="owner@example.com",
            wake_worker=False,
            unready_units_fn=lambda d, sid: ["U03"],
        )
    assert not auto.queue_path(data, "s-incomplete").exists()


def test_c2_idempotent_approval_and_argument_fingerprint_drift(tmp_path):
    """C2: duplicate approval with same fingerprint is idempotent; editing argument or diagram flips argument_changed."""
    data = tmp_path / "data"
    sdir = _make_series(data, "s-idem", ["U01", "U02"])
    first = auto.approve_and_enqueue(
        data, "s-idem", approved_by="owner@example.com", wake_worker=False, unready_units_fn=lambda d, s: []
    )
    assert first["status"] == "queued"
    assert first["argument_changed"] is False
    approved_at_1 = first["approved_at"]

    second = auto.approve_and_enqueue(
        data, "s-idem", approved_by="owner@example.com", wake_worker=False, unready_units_fn=lambda d, s: []
    )
    assert second["approved_at"] == approved_at_1

    # Adding professor-slides.json changes fingerprint
    (sdir / "units" / "U01" / "professor-slides.json").write_text('{"diagrams": []}', encoding="utf-8")
    after = auto.series_slides_status(data, "s-idem")
    assert after["argument_changed"] is True


def test_k3_stage_blocked_and_needs_attention_isolation_plus_zero_call_retry(tmp_path):
    """C5 / K3: U01 staged, U02 stage_blocked (keeps Eval receipt), U03 needs_attention; retry U02 stages with 0 model calls."""
    data = tmp_path / "data"
    _make_series(data, "s-iso", ["U01", "U02", "U03"])
    auto.approve_and_enqueue(
        data, "s-iso", approved_by="owner@example.com", wake_worker=False, unready_units_fn=lambda d, s: []
    )

    state_file = auto.state_path(data, "s-iso")
    model_calls: list[str] = []

    def fake_orchestrate(cfg, **kwargs):
        only = set(cfg.get("only_units") or ["U01", "U02", "U03"])
        state = json.loads(state_file.read_text()) if state_file.exists() else {"schema_version": "v1", "series": "s-iso", "units": {}}
        if "U01" in only:
            model_calls.append("U01")
            state["units"]["U01"] = {
                "recordings": {"__unit__": {"status": "passed", "run_dir": "/tmp/u01"}},
                "preview": {"version": "a" * 64},
            }
        if "U02" in only:
            if state["units"].get("U02", {}).get("recordings", {}).get("__unit__", {}).get("status") != "passed":
                model_calls.append("U02")
                state["units"]["U02"] = {
                    "recordings": {"__unit__": {"status": "passed", "run_dir": "/tmp/u02"}},
                    "preview": {"status": "stage_blocked", "error": "Recording is unavailable"},
                }
            else:
                # Retry after media added: 0 model calls, transitions to staged
                state["units"]["U02"]["preview"] = {"version": "b" * 64}
        if "U03" in only:
            model_calls.append("U03")
            state["units"]["U03"] = {
                "recordings": {"__unit__": {"status": "needs_attention", "error": "exceeded 2 revisions"}},
            }
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return 1, {"all_passed": False}

    res1 = auto.process_queue(data, orchestrate_fn=fake_orchestrate)
    assert res1["processed"][0]["status"] == "needs_attention"
    st1 = auto.series_slides_status(data, "s-iso")
    assert st1["units"]["U01"]["status"] == "staged"
    assert st1["units"]["U02"]["status"] == "stage_blocked"
    assert st1["units"]["U03"]["status"] == "needs_attention"
    assert model_calls == ["U01", "U02", "U03"]

    # Retry failed/blocked only -> U01 untouched, U02 stages with 0 model calls!
    auto.approve_and_enqueue(
        data, "s-iso", approved_by="owner@example.com", retry_failed_only=True, wake_worker=False, unready_units_fn=lambda d, s: []
    )
    q = json.loads(auto.queue_path(data, "s-iso").read_text())
    assert set(q["retry_only_units"]) == {"U02", "U03"}
    model_calls.clear()
    auto.process_queue(data, orchestrate_fn=fake_orchestrate)
    assert "U01" not in model_calls
    assert "U02" not in model_calls
    assert auto.series_slides_status(data, "s-iso")["units"]["U02"]["status"] == "staged"


def test_k4_fifo_two_series_orphan_running_recovery_and_catalog_untouched(tmp_path):
    """C3 / C6 / C7 / K4: FIFO across 2 series, orphan running recovers first, flock blocks duplicate worker, catalog untouched."""
    data = tmp_path / "data"
    _make_series(data, "s-first", ["U01"])
    _make_series(data, "s-second", ["U01"])

    # Pre-create published/catalog.json to verify C7 (never modified)
    pub_dir = auto.preview_root(data) / "published"
    pub_dir.mkdir(parents=True, exist_ok=True)
    cat_path = pub_dir / "catalog.json"
    cat_path.write_text('{"existing-series": {}}', encoding="utf-8")
    before_cat = cat_path.read_bytes()

    auto.approve_and_enqueue(data, "s-first", approved_by="a", wake_worker=False, unready_units_fn=lambda d, s: [])
    auto.approve_and_enqueue(data, "s-second", approved_by="a", wake_worker=False, unready_units_fn=lambda d, s: [])

    # Simulate crash leaving s-first in "running"
    q1 = auto.queue_path(data, "s-first")
    d1 = json.loads(q1.read_text())
    d1["status"] = "running"
    d1["worker_pid"] = 999999
    q1.write_text(json.dumps(d1), encoding="utf-8")

    # Verify global flock prevents concurrent worker (C3)
    lock_path = auto.preview_root(data) / "slides-worker.lock"
    with lock_path.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked_res = auto.process_queue(data, orchestrate_fn=lambda *a, **k: (0, {}))
        assert locked_res == {"locked": True, "processed": []}

    order: list[str] = []

    def complete_series(cfg, **kwargs):
        sid = cfg["series"]
        order.append(sid)
        sf = auto.state_path(data, sid)
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps({
            "schema_version": "v1",
            "series": sid,
            "units": {"U01": {"recordings": {"__unit__": {"status": "passed"}}, "preview": {"version": "c" * 64}}},
        }), encoding="utf-8")
        return 0, {"all_passed": True}

    res = auto.process_queue(data, orchestrate_fn=complete_series)
    assert res["locked"] is False
    assert order == ["s-first", "s-second"]
    assert auto.series_slides_status(data, "s-first")["status"] == "completed"
    assert auto.series_slides_status(data, "s-second")["status"] == "completed"
    # C7: published/catalog.json byte-identical
    assert cat_path.read_bytes() == before_cat


def test_c4_chapter_for_passage_ignores_cross_reference_after_semicolon():
    """Secondary Matthew cross-references after ； must not override primary chapter inheritance."""
    units = [
        {"unit_id": "U08", "passage": "馬太福音26:28的律法背景；加拉太書3:19"},
        {"unit_id": "U09", "passage": "羅馬書6–8章、加拉太書3–5章；馬太福音5:17–18作旁證"},
    ]
    assert orch._infer_unit_chapters(units) == ["mat-26-1-75", "mat-26-1-75"]


def test_run_queue_preflight_requires_typesafe_api_key(tmp_path, monkeypatch):
    """Production queue runner fails fast if TYPESAFE_API_KEY is missing."""
    data = tmp_path / "data"
    series_id = "2007-test-missing-key"
    _make_series(data, series_id, ["U01"])
    auto.approve_and_enqueue(
        data, series_id, approved_by="tester", wake_worker=False, unready_units_fn=lambda d, s: []
    )
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

    res = auto.process_queue(data)
    assert res["locked"] is False
    assert len(res["processed"]) == 1
    assert res["processed"][0]["series_id"] == series_id
    assert res["processed"][0]["status"] == "needs_attention"
    assert "TYPESAFE_API_KEY" in (res["processed"][0].get("error") or "")
    st = auto.series_slides_status(data, series_id)
    assert st["status"] == "needs_attention"
    assert "TYPESAFE_API_KEY" in (st.get("error") or "")
