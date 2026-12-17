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


def test_series_slides_status_reports_stage3_study_counts(tmp_path):
    """series_slides_status surfaces Stage 3 study ready/pending/review_required counts."""
    from backend.pipeline import scripture_study_automatic as study_auto

    data = tmp_path / "data"
    series_id = "2007-study-ui"
    _make_series(data, series_id, ["U01", "U02", "U03"])
    pub_dir = auto.preview_root(data) / "published"
    pub_dir.mkdir(parents=True, exist_ok=True)
    v1, v2, v3 = "a" * 64, "b" * 64, "c" * 64
    (pub_dir / "catalog.json").write_text(json.dumps({
        series_id: {
            "U01": {"version": v1, "study": "donehash", "study_prepare": True},
            "U02": {"version": v2, "study_prepare": True},
            "U03": {"version": v3, "study_prepare": True},
        }
    }), encoding="utf-8")
    study_auto.set_state(data, study_auto.StudyRelease(series_id, "U02", v2), "preparing")
    study_auto.set_state(data, study_auto.StudyRelease(series_id, "U03", v3), "review_required", "major mismatch")

    st = auto.series_slides_status(data, series_id)
    assert st["study_ready_count"] == 1
    assert st["study_pending_count"] == 1
    assert st["study_review_required_count"] == 1
    assert st["units"]["U01"]["study_status"] == "published"
    assert st["units"]["U02"]["study_status"] == "preparing"
    assert st["units"]["U03"]["study_status"] == "review_required"
    assert st["units"]["U03"]["study_detail"] == "major mismatch"

    summary_path = study_auto.write_triage_summary(data, series_id)
    text = summary_path.read_text(encoding="utf-8")
    assert "U03" in text and "major mismatch" in text and "U01" not in text


def test_orchestrator_render_report_includes_stage_blocked_and_scripture_diff(tmp_path):
    run_dir = tmp_path / "U18" / "attempt-4"
    (run_dir / "calls" / "abc").mkdir(parents=True)
    (run_dir / "data" / "chapter_slides" / "mat-27-1-66").mkdir(parents=True)
    (run_dir / "calls" / "abc" / "answer.json").write_text(json.dumps({
        "slides": [{"first": "S0102", "scriptures": [{"ref": "馬太福音 27:60"}]}]
    }, ensure_ascii=False), encoding="utf-8")
    (run_dir / "data" / "chapter_slides" / "mat-27-1-66" / "rec.json").write_text(json.dumps({
        "slides": [{"first": "S0102", "scriptures": []}]
    }, ensure_ascii=False), encoding="utf-8")

    md = orch.render_report({
        "series": "2007-test",
        "updated_at": "2026-12-06T00:00:00Z",
        "units": {
            "U18": {"recordings": {"__unit__": {"status": "needs_attention", "run_dir": str(run_dir), "findings": []}}},
            "U30": {"recordings": {"__unit__": {"status": "passed"}}, "preview": {"status": "stage_blocked", "error": "missing script"}},
        },
    })
    assert "stage_blocked" in md
    assert "missing script" in md
    assert "Writer vs 正規化經文差異" in md
    assert "馬太福音 27:60" in md


def test_scripture_study_run_parallel_workers_and_triage_summary(tmp_path, monkeypatch):
    import threading
    from backend.pipeline import scripture_study_automatic as study_auto

    data = tmp_path / "data"
    series_id = "2007-parallel"
    pub_dir = auto.preview_root(data) / "published"
    pub_dir.mkdir(parents=True, exist_ok=True)
    (pub_dir / "catalog.json").write_text(json.dumps({
        series_id: {
            "U01": {"version": "1" * 64, "study_prepare": True},
            "U02": {"version": "2" * 64, "study_prepare": True},
            "U03": {"version": "3" * 64, "study_prepare": True},
        }
    }), encoding="utf-8")

    seen_threads: set[int] = set()
    factory_calls = 0
    lock = threading.Lock()

    def fake_factory():
        nonlocal factory_calls
        with lock:
            factory_calls += 1
        return ("gen", "rev")

    def fake_process(d, rel, gen, rev, verify):
        with lock:
            seen_threads.add(threading.get_ident())
        study_auto.set_state(d, rel, "published")

    monkeypatch.setattr(study_auto, "process", fake_process)
    study_auto.run(data, client_factory=fake_factory, workers=3)
    assert factory_calls >= 1
    assert len(seen_threads) >= 1
    assert (auto.preview_root(data) / "study" / series_id / "triage-summary.md").is_file()


def test_process_queue_blocks_next_series_when_prior_unresolved(tmp_path):
    """Single-series discipline: do not start s-second while s-first is in needs_attention."""
    data = tmp_path / "data"
    _make_series(data, "s-first", ["U01"])
    _make_series(data, "s-second", ["U01"])
    auto.approve_and_enqueue(data, "s-first", approved_by="owner", wake_worker=False, unready_units_fn=lambda d, s: [])
    auto.approve_and_enqueue(data, "s-second", approved_by="owner", wake_worker=False, unready_units_fn=lambda d, s: [])

    ran: list[str] = []

    def fail_first(cfg, **kwargs):
        ran.append(cfg["series"])
        sf = auto.state_path(data, cfg["series"])
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps({
            "schema_version": "v1",
            "series": cfg["series"],
            "units": {"U01": {"recordings": {"__unit__": {"status": "needs_attention"}}}},
        }), encoding="utf-8")
        return 1, {"all_passed": False}

    res = auto.process_queue(data, orchestrate_fn=fail_first)
    assert ran == ["s-first"]
    assert res.get("blocked_by") == ["s-first"]
    assert auto.series_slides_status(data, "s-second")["status"] == "queued"


def test_render_report_escalates_recurring_category_from_ledger(tmp_path):
    ledger = tmp_path / "slides_one_off_repair_ledger.jsonl"
    orch._append_repair_ledger(ledger, [
        {"series": "2007-matthew-24-28", "unit_id": "U17", "category": "scripture", "slide": "S0051", "passed_after": True}
    ])
    md = orch.render_report({
        "series": "2014-romans-1",
        "updated_at": "2026-12-08T00:00:00Z",
        "units": {
            "U04": {"recordings": {"__unit__": {
                "status": "needs_attention",
                "findings": [{"slide": "S0010", "criterion": "scripture", "severity": "major", "evidence": "missing verse"}],
            }}},
        },
    }, ledger_path=ledger)
    assert "跨系列台帳升格警示" in md
    assert "2007-matthew-24-28" in md
    assert "U04(S0010)" in md


def test_repair_unit_once_enforces_one_round_cap_and_writes_ledger(tmp_path, monkeypatch):
    data = tmp_path / "data"
    sdir = _make_series(data, "2014-romans-1", ["U01"])
    run_root = sdir / "slides-orchestrator"
    att3 = run_root / "U01" / "attempt-3"
    att3.mkdir(parents=True, exist_ok=True)
    (att3 / "round1.semantic-eval.json").write_text(json.dumps({
        "checks": [{"slide": "S0012", "criterion": "faithfulness", "passed": False, "evidence": "over-compressed"}]
    }, ensure_ascii=False), encoding="utf-8")

    fake_plan = {
        "series": "2014-romans-1",
        "run_root": str(run_root),
        "units": [{
            "unit_id": "U01",
            "passage": "rom-1-1-7",
            "as_chapter": "rom-1-1-32",
            "recordings": [{
                "source_id": "__unit__",
                "passage": "rom-1-1-7",
                "status": "pending",
                "selection": {},
                "context": {},
                "unit_argument_sha256": "a" * 64,
                "decisions_sha256": "b" * 64,
            }],
        }],
    }
    monkeypatch.setattr(orch, "plan_series", lambda *a, **k: fake_plan)

    called_dirs: list[Path] = []

    def fake_run(data_root, passage, sub_id, out_dir, **kwargs):
        called_dirs.append(Path(out_dir))
        assert kwargs["revise_from"] == att3
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        return {"status": "passed"}

    staged_calls: list[str] = []

    def fake_stage(d, passage, uid, dirs, as_chapter=None):
        staged_calls.append(uid)
        return {"status": "preview", "version": "c" * 64}

    receipt = orch.repair_unit_once(
        {"series": "2014-romans-1", "series_dir": str(sdir)},
        "U01",
        data_dir=data,
        run_fn=fake_run,
        stage_fn=fake_stage,
    )
    assert receipt["status_after"] == "passed"
    assert called_dirs == [run_root / "U01" / "attempt-4"]
    assert staged_calls == ["U01"]
    ledger = data / "unit_argument_series" / orch.SLIDES_REPAIR_LEDGER
    rows = orch._load_repair_ledger(ledger)
    assert len(rows) == 1 and rows[0]["category"] == "faithfulness" and rows[0]["passed_after"] is True

    with pytest.raises(ValueError, match="1-round bounded repair"):
        orch.repair_unit_once(
            {"series": "2014-romans-1", "series_dir": str(sdir)},
            "U01",
            data_dir=data,
            run_fn=fake_run,
            stage_fn=fake_stage,
        )


def test_infer_unit_chapters_supports_non_matthew_books_and_intro_inheritance():
    units = [
        {"unit_id": "U01", "passage": "羅馬書全卷引論"},
        {"unit_id": "U02", "passage": "羅馬書1:1–7"},
        {"unit_id": "U03", "passage": "羅馬書3:10"},
        {"unit_id": "U04", "passage": "約伯記苦難敘事"},
    ]
    assert orch._infer_unit_chapters(units) == [
        "rom-1-1-32",
        "rom-1-1-32",
        "rom-3-1-31",
        "rom-3-1-31",
    ]

    # Topical/multi-book series (Ruxin 2013秋 U01): explicit cross-book passage keeps its own chapter
    # instead of inheriting a neighbor's chapter from the series's most-frequent book.
    topical = [
        {"unit_id": "U01", "passage": "歌羅西書1:15–20"},
        {"unit_id": "U02", "passage": "約翰福音1:1"},
        {"unit_id": "U03", "passage": "未指定主解經文"},
        {"unit_id": "U04", "passage": "約翰福音3:1–16"},
    ]
    assert orch._infer_unit_chapters(topical, series_title="Ruxin 專題（2013秋）：基督論護教與解經應用") == [
        "col-1-1-29",
        "jhn-1-1-51",
        "jhn-1-1-51",
        "jhn-3-1-36",
    ]


def test_resolve_chapter_supports_non_matthew_books():
    from backend.pipeline.chapter_material import resolve_chapter

    ch = resolve_chapter("rom-1-1-32")
    assert ch.passage == "rom-1-1-32"
    with pytest.raises(KeyError):
        resolve_chapter("rom-1-1-99")


def test_worker_release_detects_active_release_switch(tmp_path):
    from backend.pipeline.worker_release import active_release_handoff_target, worker_python_and_cwd

    deploy = tmp_path / "smart-answer-deploy"
    old_rel = deploy / "releases" / "aaa111"
    new_rel = deploy / "releases" / "bbb222"
    (old_rel / "backend" / ".venv" / "bin").mkdir(parents=True)
    (new_rel / "backend" / ".venv" / "bin").mkdir(parents=True)
    new_py = new_rel / "backend" / ".venv" / "bin" / "python"
    new_py.write_text("#!/bin/sh\n", encoding="utf-8")
    ptr = deploy / "active-release"
    ptr.write_text(str(old_rel) + "\n", encoding="utf-8")

    assert active_release_handoff_target(old_rel) is None
    ptr.write_text(str(new_rel) + "\n", encoding="utf-8")
    assert active_release_handoff_target(old_rel) == new_rel.resolve()
    py, cwd = worker_python_and_cwd(old_rel)
    assert py == str(new_py.resolve())
    assert cwd == new_rel.resolve()


def test_process_queue_hands_off_when_active_release_changes(tmp_path):
    data = tmp_path / "data"
    series_id = "2020-handoff-test"
    _make_series(data, series_id, ["U01"])
    auto.approve_and_enqueue(data, series_id, approved_by="tester", wake_worker=False, unready_units_fn=lambda d, s: [])

    new_rel = tmp_path / "smart-answer-deploy" / "releases" / "newsha"
    new_rel.mkdir(parents=True)
    ptr = tmp_path / "smart-answer-deploy" / "active-release"
    ptr.write_text(str(new_rel) + "\n", encoding="utf-8")

    ran = []
    woken = []
    res = auto.process_queue(
        data,
        orchestrate_fn=lambda *a, **kw: ran.append(a),
        active_release_file=ptr,
        wake_fn=lambda d: woken.append(d),
    )
    assert ran == []
    assert woken == [data.resolve()]
    assert res["handoff_release"] == str(new_rel.resolve())
    assert auto.series_slides_status(data, series_id)["status"] == "queued"


def test_process_queue_blocks_completion_when_preview_missing_from_inventory(tmp_path):
    data = tmp_path / "data"
    series_id = "2020-missing-preview"
    _make_series(data, series_id, ["U01"])
    auto.approve_and_enqueue(data, series_id, approved_by="tester", wake_worker=False, unready_units_fn=lambda d, s: [])

    def fake_orch(cfg, *, data_dir, **kw):
        sp = auto.state_path(data_dir, series_id)
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({
            "series": series_id,
            "units": {
                "U01": {
                    "recordings": {"__unit__": {"status": "passed"}},
                    "preview": {"status": "preview", "version": "deadbeef" * 8},
                }
            },
        }), encoding="utf-8")
        return 0, {}

    res = auto.process_queue(data, orchestrate_fn=fake_orch, verify_previews=True)
    assert res["processed"][0]["status"] == "stage_blocked"
    assert "Preview integrity check failed" in (res["processed"][0]["error"] or "")
    st = auto.series_slides_status(data, series_id)
    assert st["status"] == "stage_blocked"


def test_process_queue_auto_publishes_completed_series_and_fails_closed_on_error(tmp_path, monkeypatch):
    data = tmp_path / "data"
    series_id = "2020-auto-pub"
    _make_series(data, series_id, ["U01"])
    auto.approve_and_enqueue(data, series_id, approved_by="tester", wake_worker=False, unready_units_fn=lambda d, s: [])

    def fake_orch(cfg, *, data_dir, **kw):
        sp = auto.state_path(data_dir, series_id)
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({
            "series": series_id,
            "units": {
                "U01": {
                    "recordings": {"__unit__": {"status": "passed"}},
                    "preview": {"status": "preview", "version": "a" * 64},
                }
            },
        }), encoding="utf-8")
        return 0, {}

    published_calls = []
    monkeypatch.setattr(auto, "verify_completed_series_previews", lambda d, s: [])
    monkeypatch.setattr(auto, "promote", lambda d, s, sel, **kw: published_calls.append((s, sel, kw)) or len(sel))

    res = auto.process_queue(data, orchestrate_fn=fake_orch, verify_previews=True, auto_publish=True)
    assert res["processed"][0]["status"] == "completed"
    assert len(published_calls) == 1
    assert published_calls[0][0] == series_id
    assert published_calls[0][1] == {"U01": "a" * 64}
    assert published_calls[0][2]["whole"] is True
    assert published_calls[0][2]["apply"] is True
    assert published_calls[0][2]["prepare_study"] is True

    # Fail-closed if promote raises
    series_fail = "2020-auto-pub-fail"
    _make_series(data, series_fail, ["U01"])
    auto.approve_and_enqueue(data, series_fail, approved_by="tester", wake_worker=False, unready_units_fn=lambda d, s: [])

    def fake_orch_fail(cfg, *, data_dir, **kw):
        sp = auto.state_path(data_dir, series_fail)
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({
            "series": series_fail,
            "units": {
                "U01": {
                    "recordings": {"__unit__": {"status": "passed"}},
                    "preview": {"status": "preview", "version": "b" * 64},
                }
            },
        }), encoding="utf-8")
        return 0, {}

    def boom(*a, **kw):
        raise ValueError("catalog locked or invalid")

    monkeypatch.setattr(auto, "promote", boom)
    res2 = auto.process_queue(data, orchestrate_fn=fake_orch_fail, verify_previews=True, auto_publish=True)
    assert res2["processed"][0]["status"] == "stage_blocked"
    assert "Auto-publish failed" in (res2["processed"][0]["error"] or "")


def test_cross_series_rejection_red_flags_and_render_report(tmp_path):
    series_root = tmp_path / "unit_argument_series"
    for s in ("s1", "s2", "s3"):
        p = series_root / s / "slides-orchestrator" / "U01" / "attempt-1" / "data" / "chapter_slides" / "rom-1-1-32"
        p.mkdir(parents=True)
        (p / "rec.rejected.json").write_text(json.dumps({
            "problems": ["T: 無法在和合本 rom-1-17 第 17 節唯一定位「以至於信」"]
        }, ensure_ascii=False), encoding="utf-8")
    flags = orch.cross_series_rejection_red_flags(series_root, min_series=3)
    assert len(flags) == 1
    assert flags[0]["category"] == "cuv_inline_note_span_mismatch"
    assert flags[0]["series_count"] == 3
    md = orch.render_report(
        {"series": "s3", "updated_at": "2026-12-08T00:00:00Z", "units": {}},
        ledger_path=series_root / orch.SLIDES_REPAIR_LEDGER,
    )
    assert "跨系列確定性退回紅燈" in md
    assert "cuv_inline_note_span_mismatch" in md


def test_worker_release_hands_off_from_worktree_for_production_data(tmp_path, monkeypatch):
    from backend.pipeline import worker_release

    prod_church = tmp_path / "church"
    prod_data = prod_church / "web" / "data"
    prod_data.mkdir(parents=True)
    worktree = tmp_path / "smart-answer-worktrees" / "wkp-986-stale"
    worktree.mkdir(parents=True)
    live_rel = tmp_path / "smart-answer-deploy" / "releases" / "live4550"
    (live_rel / "backend" / ".venv" / "bin").mkdir(parents=True)
    live_py = live_rel / "backend" / ".venv" / "bin" / "python"
    live_py.write_text("#!/bin/sh\n", encoding="utf-8")
    ptr = tmp_path / "smart-answer-deploy" / "active-release"
    ptr.write_text(str(live_rel) + "\n", encoding="utf-8")

    monkeypatch.setattr(worker_release, "PRODUCTION_DATA_ROOT", prod_church)
    monkeypatch.setattr(worker_release, "PRODUCTION_ACTIVE_RELEASE_FILE", ptr)

    # Production data_dir from a stale worktree MUST hand off to active-release.
    py, cwd = worker_release.worker_python_and_cwd(worktree, data_dir=prod_data)
    assert py == str(live_py.resolve())
    assert cwd == live_rel.resolve()

    # Non-production data_dir (e.g. test tmp_path) stays on the caller's repo_root.
    local_data = tmp_path / "local-data"
    local_data.mkdir()
    _, local_cwd = worker_release.worker_python_and_cwd(worktree, data_dir=local_data)
    assert local_cwd == worktree.resolve()


def test_wake_uses_explicit_module_name_not_dunder_main(tmp_path, monkeypatch):
    from backend.pipeline import scripture_study_automatic as study_auto

    data = tmp_path / "data"
    data.mkdir()
    spawned = []

    def fake_popen(cmd, **kw):
        spawned.append(cmd)
        return None

    monkeypatch.setattr(auto.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(study_auto.subprocess, "Popen", fake_popen)

    auto.wake(data)
    study_auto.wake(data)
    assert spawned[0][1:3] == ["-m", "backend.pipeline.series_slides_automatic"]
    assert spawned[1][1:3] == ["-m", "backend.pipeline.scripture_study_automatic"]


def test_skip_slides_flag_prevents_auto_enqueue(tmp_path):
    from backend.pipeline import series_unit_pipeline as sup

    data = tmp_path / "data"
    (data / "config").mkdir(parents=True)
    (data / "config" / "sermon_series.json").write_text(
        json.dumps([{"id": "Ruxin 問答", "skip_slides": True}], ensure_ascii=False),
        encoding="utf-8",
    )
    sdir = data / "unit_argument_series" / "Ruxin 問答"
    sdir.mkdir(parents=True)
    (sdir / "segmentation.json").write_text(json.dumps({"units": [{"unit_id": "U001"}]}), encoding="utf-8")

    st = auto.series_slides_status(data, "Ruxin 問答")
    assert st["status"] == "skipped"
    assert st["skip_slides"] is True

    res = sup.maybe_auto_enqueue_slides("Ruxin 問答", data_base_dir=data)
    assert res is not None and res["status"] == "skipped"
    assert not (sdir / "slides-orchestrator" / "queue.json").exists()


def test_non_argument_units_excluded_from_series_counts_and_slides(tmp_path):
    from backend.pipeline import series_unit_reader as reader

    data = tmp_path / "data"
    sdir = data / "unit_argument_series" / "test-series"
    (sdir / "units" / "U01").mkdir(parents=True)
    (sdir / "units" / "U01" / "unit-argument.json").write_text(json.dumps({"nodes": {}}), encoding="utf-8")
    (sdir / "segmentation.json").write_text(
        json.dumps({"series": "Test", "sources": [], "units": [{"unit_id": "U01"}, {"unit_id": "U02"}]}),
        encoding="utf-8",
    )
    (sdir / "review_triage.json").write_text(
        json.dumps({"non_argument_units": ["U02"]}),
        encoding="utf-8",
    )
    st = auto.series_slides_status(data, "test-series")
    assert st["unit_count"] == 1
    assert reader._non_argument_unit_ids(sdir) == {"U02"}
