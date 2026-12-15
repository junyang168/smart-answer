import hashlib
import json
from pathlib import Path

import pytest

from backend.pipeline import series_unit_pipeline as P


def _write_catalog(root, items):
    config = root / "config"
    config.mkdir()
    (config / "sermon_series.json").write_text(json.dumps([
        {"id": "2016 NYSC 專題：馬太福音釋經（五）", "sermons": items}]))
    for item in items:
        script = root / "script_review" / f"{item}.json"
        script.parent.mkdir(exist_ok=True)
        script.write_text(json.dumps([{"index": "71", "text": "第一講重點論述。"}]))
        context = root / "transcript_review" / item / "context.json"
        context.parent.mkdir(parents=True)
        context.write_text(json.dumps({"script_sha256": hashlib.sha256(script.read_bytes()).hexdigest()}))


def test_discover_lecture_specs_uses_catalog_order_and_api_items(tmp_path):
    items = ["第二", "第一", "第三"]
    _write_catalog(tmp_path, items)
    title, specs = P.discover_lecture_specs("2016-nysc-matthew-5", data_base_dir=tmp_path)
    assert title == "2016 NYSC 專題：馬太福音釋經（五）"
    assert [s.lecture for s in specs] == ["L1", "L2", "L3"]
    assert [s.source_id for s in specs] == items
    assert [json.loads(s.path.read_bytes())["item"] for s in specs] == items
    with pytest.raises(ValueError, match="complete series"):
        P.discover_lecture_specs("2016-nysc-matthew-5", tmp_path, lecture_paths=[Path("第一.json")])


def test_phase_a_runs_without_opus_and_phase_b_reuses_stage1(tmp_path, monkeypatch):
    item = "2016 NYSC 專題：馬太福音釋經（五）1"
    _write_catalog(tmp_path, [item])

    opus_calls = []

    def fail_opus(*_args, **_kwargs):
        raise AssertionError("Phase A must never instantiate Claude Opus")

    monkeypatch.setattr(P, "_build_opus_clients", fail_opus)

    class FakeGPT:
        backend = "codex_subscription"
        model = "gpt-6.1-sol"
        reasoning_effort = "medium"

    # Stub segmentation, plan, argument, fidelity, and roundtrip to verify phase isolation
    monkeypatch.setattr(
        P.seg,
        "build_paragraph_cards",
        lambda series, client, cache_dir: {"L1": [{"pk": "L1-S0001", "chars": 7, "summary": "論述", "is_pure_shell": False}]},
    )
    monkeypatch.setattr(
        P.seg,
        "segment_series",
        lambda series, cards, client, cache_dir: {
            "version": "series_unit_segmentation_v1",
            "series": series.series_name,
            "sources": [{"lecture": "L1", "source_id": "2016 NYSC 專題：馬太福音釋經（五）1", "file": str(series.lectures[0].spec.path), "sha256": series.lectures[0].file_sha256, "body_sha256": series.lectures[0].body_sha256}],
            "units": [{"unit_id": "U01", "title": "單元一", "passage": "太 1", "cross_lecture": False, "seam_evidence": None, "ranges": ["L1-S0001"]}],
            "non_argument_paragraphs": [],
        },
    )
    def fake_verify_seams(series, segmentation, cards, client, cache_dir):
        assert "units" in segmentation
        return []

    monkeypatch.setattr(P.seg, "verify_split_seams", fake_verify_seams)
    monkeypatch.setattr(P.unit_plan, "run", lambda m, u, ports: (u / "unit-plan.json").write_text("{}", encoding="utf-8"))

    def fake_unit_arg(plan_dir, root, ports):
        payload = {
            "version": "unit_argument_candidate_v1",
            "sources": [{"source_id": "2016 NYSC 專題：馬太福音釋經（五）1", "file_sha256": "0" * 64, "body_sha256": "1" * 64}],
            "sentences": [{"sentence_id": "S0001-1", "source_id": "2016 NYSC 專題：馬太福音釋經（五）1", "paragraph": "S0001", "text": "第一講重點論述。", "time": "00:00", "start": 0, "end": 7, "modality": "spoken"}],
            "nodes": {"C001": {"kind": "claim", "statement": "重點論述", "at": [1]}},
            "edges": [],
            "question_states": [],
            "gaps": [],
        }
        (Path(root) / "unit-argument.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(P.unit_arg, "run", fake_unit_arg)
    monkeypatch.setattr(P.fidelity, "prefilter", lambda rows, fid_dir, ports: {r["job_id"]: 0.8 for r in rows})

    stage1_calls = []
    stage2_calls = []

    def fake_roundtrip(sample_path, out_dir, **kwargs):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        if kwargs.get("stage1_only"):
            stage1_calls.append(kwargs)
            (out_dir / "02_blind_reconstruction.json").write_text('{"gaps": []}', encoding="utf-8")
            return {"stage1_gaps": 0}
        stage2_calls.append(kwargs)
        (out_dir / "04_structured_diff_report.json").write_text('{"summary_metrics": {}}', encoding="utf-8")
        return {"stage1_gaps": 0}

    monkeypatch.setattr(P.roundtrip, "run_verification", fake_roundtrip)

    res_a = P.run_phase_a("2016-nysc-matthew-5", data_base_dir=tmp_path, gpt_client=FakeGPT())
    assert res_a["unit_count"] == 1
    assert len(stage1_calls) == 1
    assert len(stage2_calls) == 0

    unit_dir = tmp_path / "unit_argument_series" / "2016-nysc-matthew-5" / "units" / "U01"
    assert (unit_dir / "fidelity" / "prefilter.json").exists()
    assert not (unit_dir / "fidelity_summary.json").exists()

    class FakeOpus:
        model = "claude-opus-5-5"

    def fake_judge(candidate, fid_dir, client):
        opus_calls.append(client.model)
        return {"records": 1, "findings": [], "needs_look": []}

    monkeypatch.setattr(P.fidelity, "run_judge", fake_judge)

    res_b = P.run_phase_b(
        "2016-nysc-matthew-5",
        data_base_dir=tmp_path,
        gpt_client=FakeGPT(),
        opus_judge_client=FakeOpus(),
        opus_attr_client=FakeOpus(),
    )
    assert res_b["unit_count"] == 1
    assert opus_calls == ["claude-opus-5-5"]
    assert len(stage2_calls) == 1
    assert stage2_calls[0]["reuse_stage1"] is True
    assert (unit_dir / "fidelity_summary.json").exists()
    assert (unit_dir / "roundtrip_diff.json").exists()


def test_quota_waiting_client_sleeps_on_quota_and_retries():
    sleeps = []
    attempts = {"n": 0}

    class FlakyOpus:
        model = "claude-opus-5-5"
        backend = "claude_subscription"
        call_artifacts = None

        def generate_json(self, system_prompt, user_prompt, json_schema):
            attempts["n"] += 1
            seen_dirs.append(Path(self.call_artifacts).name if self.call_artifacts else None)
            if attempts["n"] == 1:
                raise RuntimeError("You hit your 5-hour limit; resets in 1m10s")
            if attempts["n"] == 2:
                raise RuntimeError("temporary transport hiccup")
            return {"ok": True}

    seen_dirs = []
    wrapped = P.QuotaWaitingClient(
        FlakyOpus(),
        sleep_fn=sleeps.append,
        transient_backoff_seconds=5.0,
    )
    wrapped.call_artifacts = "/tmp/stage2_judge_artifacts"
    assert wrapped.generate_json("sys", "usr", {}) == {"ok": True}
    assert sleeps == [100, 5.0]  # 70s + 30s buffer from reset_seconds, then 5s transient backoff
    assert seen_dirs == [
        "stage2_judge_artifacts",
        "stage2_judge_artifacts__quota_1",
        "stage2_judge_artifacts__retry_1_1",
    ]


def test_explicit_filename_cannot_bypass_the_api(tmp_path):
    from backend.api.sc_api.transcript_review import ReviewError

    old_file = tmp_path / "script_published" / "missing.json"
    old_file.parent.mkdir()
    old_file.write_text('{"script": [{"text":"obsolete"}]}')
    with pytest.raises(ReviewError, match="圖文審核資料"):
        P.discover_lecture_specs("missing-series", tmp_path, lecture_paths=[old_file])


def test_saved_segmentation_requires_current_api_sources(tmp_path):
    _write_catalog(tmp_path, ["one"])
    series_dir = tmp_path / "unit_argument_series" / "2016-nysc-matthew-5"
    series_dir.mkdir(parents=True)
    (series_dir / "segmentation.json").write_text(json.dumps({
        "sources": [{"lecture": "L1", "source_id": "one", "sha256": "0" * 64}]}))
    with pytest.raises(ValueError, match="differs from current series API sources"):
        P.run_phase_a("2016-nysc-matthew-5", data_base_dir=tmp_path, gpt_client=object())


def test_segment_cli_prepares_manifests_without_generating_units(tmp_path, monkeypatch):
    called = []
    def prepare(series, **kwargs):
        called.append((series, kwargs["offline_dir"], kwargs["include_unconfirmed"]))
        return {"U01": tmp_path / "U01" / "unit-manifest.json"}
    monkeypatch.setattr(P, "prepare_series_units", prepare)
    monkeypatch.setattr(P, "run_phase_a", lambda *a, **kw: pytest.fail("unexpected generation"))
    assert P.main(["--series", "eight", "--phase", "segment", "--offline-dir", str(tmp_path),
                   "--include-unconfirmed"]) == 0
    assert called == [("eight", tmp_path, True)]


def test_unit_manifest_rejects_raw_script_even_with_matching_hash(tmp_path):
    path = tmp_path / "old.json"
    path.write_text('{"script": [{"text": "old"}]}')
    manifest = tmp_path / "unit-manifest.json"
    manifest.write_text(json.dumps({"sources": [{"source_id": "old", "file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "ranges": [{"first": "S0001", "last": "S0001"}]}]}))
    with pytest.raises(ValueError, match="Unsupported argument source schema"):
        P.unit_plan.read_unit(manifest)


def test_phase_b_and_recheck_cli_forward_review_model(tmp_path, monkeypatch):
    seen = []

    def fake_phase_b(series, **kwargs):
        seen.append(("phase_b", series, kwargs["review_model"], kwargs["auto_load"]))
        return {"phase": "b", "units": []}

    def fake_recheck(series, units, **kwargs):
        seen.append(("recheck", series, units, kwargs["review_model"]))
        return {"phase": "recheck", "units": []}

    monkeypatch.setattr(P, "run_phase_b", fake_phase_b)
    monkeypatch.setattr(P, "recheck_fidelity", fake_recheck)

    assert P.main(["--series", "2012-nysc-matthew-3", "--phase", "b", "--data-base-dir", str(tmp_path)]) == 0
    assert P.main(["--series", "2012-nysc-matthew-3", "--phase", "b", "--review-model", "failover", "--no-load",
                   "--data-base-dir", str(tmp_path)]) == 0
    assert P.main(["--series", "2012-nysc-matthew-3", "--phase", "recheck", "--units", "U02",
                   "--review-model", "claude-opus-5-5", "--data-base-dir", str(tmp_path)]) == 0

    assert seen == [
        ("phase_b", "2012-nysc-matthew-3", "gemini-4-neon-high", True),
        ("phase_b", "2012-nysc-matthew-3", "failover", False),
        ("recheck", "2012-nysc-matthew-3", ["U02"], "claude-opus-5-5"),
    ]


def test_phase_b_auto_loads_clean_units_and_skips_dirty_units(tmp_path, monkeypatch):
    from backend.pipeline import unit_argument_load as loader

    series_dir = tmp_path / "unit_argument_series" / "2012-nysc-matthew-3" / "units"
    for uid, clean in (("U01", True), ("U02", False)):
        u = series_dir / uid
        u.mkdir(parents=True)
        (u / "unit-argument.json").write_text(json.dumps({"nodes": {"C1": {}}}), encoding="utf-8")
        (u / "fidelity_summary.json").write_text(
            json.dumps({"total_nodes": 1, "faithful": 1 if clean else 0, "changed": 0 if clean else 1, "added": 0, "findings": [] if clean else [{"id": "C1"}]}),
            encoding="utf-8",
        )
        (u / "roundtrip_diff.json").write_text(
            json.dumps({"summary_metrics": {"core_units_missing": 0, "core_units_partial": 0, "omission_count": 0,
                                            "distortion_count": 0, "noise_count": 0, "silent_omission_count": 0,
                                            "true_extraction_gap_count": 0}}),
            encoding="utf-8",
        )

    synced = []
    monkeypatch.setattr(
        loader,
        "sync_unit",
        lambda conn, unit_dir, *, series_id, unit_id, **kw: (synced.append(unit_id) or {"status": "loaded", "unit_id": unit_id}),
    )

    class FakeReviewer:
        model = "gemini-4-neon-high"

    res = P.run_phase_b(
        "2012-nysc-matthew-3",
        data_base_dir=tmp_path,
        opus_judge_client=FakeReviewer(),
        opus_attr_client=FakeReviewer(),
        auto_load=True,
        db_conn=object(),
    )
    assert synced == ["U01"]
    by_uid = {u["unit_id"]: u for u in res["units"]}
    assert by_uid["U01"]["clean"] is True and by_uid["U01"]["db_sync"]["status"] == "loaded"
    assert by_uid["U02"]["clean"] is False and by_uid["U02"]["db_sync"]["status"] == "skipped"


def test_phase_b_parallel_workers_isolate_clients_and_serialize_db_sync(tmp_path, monkeypatch):
    import threading
    from backend.pipeline import unit_argument_load as loader

    series_dir = tmp_path / "unit_argument_series" / "2007-matthew-24-28" / "units"
    for uid in ("U01", "U02", "U03"):
        u = series_dir / uid
        (u / "fidelity").mkdir(parents=True)
        (u / "unit-argument.json").write_text(json.dumps({"nodes": {"C1": {}}}), encoding="utf-8")
        (u / "fidelity" / "prefilter.json").write_text(json.dumps({"records": 1, "needs_look": []}), encoding="utf-8")

    built_clients = []

    def fake_build(model="gemini-4-neon-high"):
        c = type("FakeClient", (), {"model": model})()
        built_clients.append(c)
        return c, c

    monkeypatch.setattr(P, "_build_review_clients", fake_build)
    monkeypatch.setattr(P, "_build_gpt_client", lambda: object())
    monkeypatch.setattr(P.fidelity, "run_judge", lambda cand, fid_dir, client: {"records": 1, "findings": [], "needs_look": []})

    def fake_rt(sample_path, out_dir, **kw):
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / "04_structured_diff_report.json").write_text(
            json.dumps({"summary_metrics": {"core_units_missing": 0, "core_units_partial": 0, "omission_count": 0,
                                            "distortion_count": 0, "noise_count": 0, "silent_omission_count": 0,
                                            "true_extraction_gap_count": 0}}),
            encoding="utf-8",
        )
        return {}

    monkeypatch.setattr(P.roundtrip, "run_verification", fake_rt)

    in_sync = threading.Event()
    overlap = []

    def fake_sync(conn, unit_dir, *, series_id, unit_id, **kw):
        if in_sync.is_set():
            overlap.append(unit_id)
        in_sync.set()
        try:
            return {"status": "loaded", "unit_id": unit_id}
        finally:
            in_sync.clear()

    monkeypatch.setattr(loader, "sync_unit", fake_sync)

    res = P.run_phase_b(
        "2007-matthew-24-28",
        data_base_dir=tmp_path,
        workers=3,
        auto_load=True,
        db_conn=object(),
    )
    assert [u["unit_id"] for u in res["units"]] == ["U01", "U02", "U03"]
    assert len(built_clients) == 3 and len({id(c) for c in built_clients}) == 3
    assert overlap == []
    assert (tmp_path / "unit_argument_series" / "2007-matthew-24-28" / "review_triage.json").exists()


def test_tiered_unit_is_clean_allows_low_severity_and_noise_but_blocks_high_medium():
    clean_fid = {"total_nodes": 5, "faithful": 5, "changed": 0, "added": 0, "findings": []}
    # Low-severity omission + noise_count=1 passes tiered gate
    low_rt = {
        "summary_metrics": {
            "core_units_missing": 0,
            "core_units_partial": 1,
            "omission_count": 1,
            "distortion_count": 0,
            "noise_count": 1,
        },
        "core_argument_omissions": [{"omission_id": "O1", "severity": "low", "category": "minor_detail"}],
        "stance_and_logic_distortions": [],
        "non_argument_noise": [{"noise_id": "N1", "reason": "边方向技术说明"}],
    }
    ok, reasons = P.unit_is_clean(clean_fid, low_rt)
    assert ok is True and reasons == []

    # Medium omission blocks
    med_rt = {
        **low_rt,
        "core_argument_omissions": [{"omission_id": "O1", "severity": "medium", "category": "missing_warrant"}],
    }
    ok2, reasons2 = P.unit_is_clean(clean_fid, med_rt)
    assert ok2 is False and any("high/medium omissions=1" in r for r in reasons2)

    # High distortion blocks
    high_dist = {
        **low_rt,
        "core_argument_omissions": [],
        "stance_and_logic_distortions": [{"distortion_id": "D1", "severity": "high", "category": "stance_flip"}],
    }
    ok3, reasons3 = P.unit_is_clean(clean_fid, high_dist)
    assert ok3 is False and any("high/medium distortions=1" in r for r in reasons3)

    # Core unit missing blocks even without detailed omission list
    missing_rt = {
        "summary_metrics": {"core_units_missing": 1, "omission_count": 0, "distortion_count": 0},
        "core_argument_omissions": [],
        "stance_and_logic_distortions": [],
    }
    ok4, reasons4 = P.unit_is_clean(clean_fid, missing_rt)
    assert ok4 is False and any("core_units_missing=1" in r for r in reasons4)


def test_series_review_triage_separates_systemic_patterns_from_one_offs_and_cli(tmp_path):
    units_root = tmp_path / "unit_argument_series" / "demo-series" / "units"
    # U01: clean except reconstructor meta-noise
    # U02: clean except reconstructor meta-noise (2 units -> reviewer_reconstructor_meta_noise)
    # U03: blocked by Fidelity scheduling question + scheduling cue
    # U04: blocked by Fidelity scheduling question (2 units -> generation_scheduling_as_node + fidelity_cluster)
    # U05: blocked by one-off high distortion
    fixtures = {
        "U01": (
            {"total_nodes": 3, "faithful": 3, "changed": 0, "added": 0, "findings": []},
            {
                "summary_metrics": {"core_units_missing": 0, "noise_count": 1},
                "core_argument_omissions": [],
                "stance_and_logic_distortions": [],
                "non_argument_noise": [{"reason": "输入图边方向相反"}],
            },
        ),
        "U02": (
            {"total_nodes": 3, "faithful": 3, "changed": 0, "added": 0, "findings": []},
            {
                "summary_metrics": {"core_units_missing": 0, "noise_count": 1},
                "core_argument_omissions": [],
                "stance_and_logic_distortions": [],
                "non_argument_noise": [{"reason": "本模块节点无显式连边"}],
            },
        ),
        "U03": (
            {
                "total_nodes": 3, "faithful": 2, "changed": 0, "added": 1,
                "findings": [{"id": "Q1", "kind": "Question", "verdict": "added", "reason": "场务进度预告：明天再谈"}],
            },
            {"summary_metrics": {"core_units_missing": 0}, "core_argument_omissions": [], "stance_and_logic_distortions": []},
        ),
        "U04": (
            {
                "total_nodes": 3, "faithful": 2, "changed": 0, "added": 1,
                "findings": [{"id": "Q1", "kind": "Question", "verdict": "added", "reason": "这段先不讲，等一下再串起来"}],
            },
            {"summary_metrics": {"core_units_missing": 0}, "core_argument_omissions": [], "stance_and_logic_distortions": []},
        ),
        "U05": (
            {"total_nodes": 3, "faithful": 3, "changed": 0, "added": 0, "findings": []},
            {
                "summary_metrics": {"core_units_missing": 0, "distortion_count": 1},
                "core_argument_omissions": [],
                "stance_and_logic_distortions": [{"distortion_id": "D1", "severity": "high", "category": "scope_shift"}],
            },
        ),
    }
    for uid, (fid, rt) in fixtures.items():
        u = units_root / uid
        u.mkdir(parents=True)
        (u / "fidelity_summary.json").write_text(json.dumps(fid, ensure_ascii=False), encoding="utf-8")
        (u / "roundtrip_diff.json").write_text(json.dumps(rt, ensure_ascii=False), encoding="utf-8")

    report = P.series_review_triage("demo-series", data_base_dir=tmp_path)
    assert report["ready_for_db"] == ["U01", "U02"]
    assert [b["unit_id"] for b in report["blocked_units"]] == ["U03", "U04", "U05"]
    patterns = {p["pattern"]: p for p in report["suspected_systemic_patterns"]}
    assert "generation_scheduling_as_node" in patterns
    assert patterns["generation_scheduling_as_node"]["units"] == ["U03", "U04"]
    assert "reviewer_reconstructor_meta_noise" in patterns
    assert patterns["reviewer_reconstructor_meta_noise"]["units"] == ["U01", "U02"]
    assert report["one_off_units"] == ["U05"]
    assert report["systemic_action_recommended"] is True
    assert (tmp_path / "unit_argument_series" / "demo-series" / "review_triage.json").exists()

    # CLI --phase triage returns 0
    assert P.main(["--series", "demo-series", "--phase", "triage", "--data-base-dir", str(tmp_path)]) == 0


def test_clean_incomplete_call_dirs_removes_only_interrupted_and_failed(tmp_path):
    series_dir = tmp_path / "unit_argument_series" / "demo-series"
    h_ok = "a" * 64
    h_no_exit = "b" * 64
    h_bad_exit = "c" * 64
    h_req_only = "d" * 64

    # Completed subscription call -> must survive
    ok_dir = series_dir / "units" / "U01" / "gpt" / h_ok / "transport"
    ok_dir.mkdir(parents=True)
    (ok_dir / "invocation.json").write_text("{}", encoding="utf-8")
    (ok_dir / "exit.json").write_text(json.dumps({"returncode": 0}), encoding="utf-8")
    (ok_dir.parent / "request.json").write_text("{}", encoding="utf-8")
    (ok_dir.parent / "response.json").write_text("{}", encoding="utf-8")

    # Interrupted subscription call (no exit.json) -> whole hash dir removed
    no_exit_dir = series_dir / "units" / "U01" / "gpt" / h_no_exit / "transport"
    no_exit_dir.mkdir(parents=True)
    (no_exit_dir / "invocation.json").write_text("{}", encoding="utf-8")
    (no_exit_dir.parent / "request.json").write_text("{}", encoding="utf-8")

    # Failed subscription call (returncode != 0) -> whole hash dir removed
    bad_exit_dir = series_dir / "units" / "U02" / "gpt" / h_bad_exit / "transport"
    bad_exit_dir.mkdir(parents=True)
    (bad_exit_dir / "invocation.json").write_text("{}", encoding="utf-8")
    (bad_exit_dir / "exit.json").write_text(json.dumps({"returncode": 1}), encoding="utf-8")

    # Direct API call with request.json but no response.json -> removed
    req_only_dir = series_dir / "units" / "U03" / "gpt" / h_req_only
    req_only_dir.mkdir(parents=True)
    (req_only_dir / "request.json").write_text("{}", encoding="utf-8")

    # Stage 2 slides-orchestrator dir must NEVER be touched
    slides_dir = series_dir / "slides-orchestrator" / "U01" / "attempt-1" / "calls" / h_req_only
    slides_dir.mkdir(parents=True)
    (slides_dir / "request.json").write_text("{}", encoding="utf-8")

    removed = P.clean_incomplete_call_dirs(series_dir)
    assert removed == [
        f"units/U01/gpt/{h_no_exit}",
        f"units/U02/gpt/{h_bad_exit}",
        f"units/U03/gpt/{h_req_only}",
    ]
    assert ok_dir.exists()
    assert slides_dir.exists()
    assert not no_exit_dir.parent.exists()
    assert not bad_exit_dir.parent.exists()
    assert not req_only_dir.exists()
