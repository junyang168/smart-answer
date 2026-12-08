"""Unit tests for Step 1 batching, independent_lectures mode, and series_batch_runner (#986)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend.pipeline import series_batch_runner as batch
from backend.pipeline import series_unit_segmentation as seg


def _make_projected_series(lecture_sizes: list[int]) -> seg.ProjectedSeries:
    lectures: list[seg.ProjectedLecture] = []
    by_pk: dict[str, seg.ProjectedParagraph] = {}
    all_pks: list[str] = []
    for lidx, count in enumerate(lecture_sizes, 1):
        label = f"L{lidx}"
        paras: list[seg.ProjectedParagraph] = []
        for pidx in range(1, count + 1):
            pk = f"{label}-S{pidx:04d}"
            text = f"這是第 {lidx} 講第 {pidx} 段釋經內容。"
            p = seg.ProjectedParagraph(
                pk=pk,
                lecture=label,
                source_id=f"item_{lidx}",
                paragraph_key=f"S{pidx:04d}",
                index=pidx,
                text=text,
                chars=len(text),
                is_empty=False,
            )
            paras.append(p)
            by_pk[pk] = p
            all_pks.append(pk)
        spec = seg.LectureSpec(label, f"item_{lidx}", Path(f"/tmp/item_{lidx}.json"))
        lectures.append(
            seg.ProjectedLecture(
                spec=spec,
                file_sha256=f"fsha_{lidx}",
                body_sha256=f"bsha_{lidx}",
                paragraphs=paras,
                headings=[],
            )
        )
    return seg.ProjectedSeries(
        series_name="測試系列",
        lectures=lectures,
        by_pk=by_pk,
        lecture_order={lec.spec.lecture: i for i, lec in enumerate(lectures)},
        all_pks=all_pks,
        empty_pks=set(),
    )


def test_step1_batching_chunks_long_lectures_and_verifies_pks(tmp_path: Path) -> None:
    series = _make_projected_series([5])
    calls: list[dict[str, Any]] = []

    class FakeStep1Client:
        model = "fake-gpt"

        def generate_json(self, *, system_prompt: str, user_prompt: str, json_schema: dict[str, Any], **kw: Any) -> dict[str, Any]:
            payload = json.loads(user_prompt)
            calls.append(payload)
            return {
                "cards": [
                    {"pk": p["pk"], "summary": f"摘要 {p['pk']}", "is_pure_shell": False}
                    for p in payload["paragraphs"]
                ]
            }

    cards = seg.build_paragraph_cards(series, FakeStep1Client(), tmp_path, step1_batch_size=2)
    assert len(calls) == 3  # 2 + 2 + 1
    assert [c["batch_index"] for c in calls] == [1, 2, 3]
    assert all(c["batch_count"] == 3 for c in calls)
    assert [c["pk"] for c in cards["L1"]] == ["L1-S0001", "L1-S0002", "L1-S0003", "L1-S0004", "L1-S0005"]

    # Second call hits cache with zero new model calls
    calls.clear()
    cached = seg.build_paragraph_cards(series, FakeStep1Client(), tmp_path, step1_batch_size=2)
    assert len(calls) == 0
    assert cached == cards


def test_independent_lectures_segments_per_lecture_without_cross_seams(tmp_path: Path) -> None:
    series = _make_projected_series([3, 2])
    cards_by_lecture = {
        "L1": [
            {"pk": f"L1-S{i:04d}", "chars": 15, "summary": f"L1.{i}", "is_pure_shell": False}
            for i in range(1, 4)
        ],
        "L2": [
            {"pk": f"L2-S{i:04d}", "chars": 15, "summary": f"L2.{i}", "is_pure_shell": False}
            for i in range(1, 3)
        ],
    }
    step2_calls: list[dict[str, Any]] = []

    class FakeStep2Client:
        model = "fake-gpt"

        def generate_json(self, *, system_prompt: str, user_prompt: str, json_schema: dict[str, Any], **kw: Any) -> dict[str, Any]:
            payload = json.loads(user_prompt)
            step2_calls.append(payload)
            lec = payload["lectures"][0]
            pks = [c["pk"] for c in lec["cards"]]
            return {
                "units": [
                    {
                        "unit_id": "U01",
                        "title": f"主題 {lec['lecture']}",
                        "passage": "經文",
                        "cross_lecture": False,
                        "seam_evidence": None,
                        "ranges": [f"{pks[0]}..{pks[-1]}"],
                    }
                ],
                "non_argument_paragraphs": [],
            }

    result = seg.segment_series(
        series, cards_by_lecture, FakeStep2Client(), tmp_path, independent_lectures=True
    )
    assert len(step2_calls) == 2
    assert all(c["seams"] == [] for c in step2_calls)
    assert [u["unit_id"] for u in result["units"]] == ["U01", "U02"]
    assert all(u["cross_lecture"] is False for u in result["units"])
    assert result["units"][0]["ranges"] == ["L1-S0001..L1-S0003"]
    assert result["units"][1]["ranges"] == ["L2-S0001..L2-S0002"]


def _write_fake_catalog(data_dir: Path) -> None:
    cfg = data_dir / "config"
    cfg.mkdir(parents=True)
    sermons = [
        {"item": "aud_1", "type": "audio"},
        {"item": "aud_2", "type": "audio"},
        {"item": "vid_1", "type": "video"},
        {"item": "ruxin_1", "type": "audio"},
        {"item": "qa_1", "type": "audio"},
        {"item": "unk_1", "type": None},
    ]
    series = [
        {"id": "excluded-series", "title": "排除系列", "group": "馬太福音", "sermons": ["aud_1"], "argument_excluded": True},
        {"id": "loaded-series", "title": "已入庫系列", "group": "馬太福音", "sermons": ["aud_1"]},
        {"id": "video-unready", "title": "視頻未就緒", "group": "羅馬書", "sermons": ["vid_1"]},
        {"id": "video-ready", "title": "視頻已就緒", "group": "羅馬書", "sermons": ["vid_1"], "slides_ready": True},
        {"id": "Ruxin 羅馬書", "title": "Ruxin 羅馬書", "group": "羅馬書", "sermons": ["ruxin_1"]},
        {"id": "bible-hermeneutics", "title": "聖經與解經", "group": "聖經與解經", "sermons": ["aud_1", "aud_2"]},
        {"id": "qa-misc", "title": "問答", "group": "問答與雜題", "sermons": ["qa_1"]},
        {"id": "unknown-media", "title": "未知媒體", "group": "專題講論", "sermons": ["unk_1"]},
    ]
    (cfg / "sermon.json").write_text(json.dumps(sermons, ensure_ascii=False), encoding="utf-8")
    (cfg / "sermon_series.json").write_text(json.dumps(series, ensure_ascii=False), encoding="utf-8")


def test_classify_catalog_series_enforces_all_fail_closed_gates(tmp_path: Path) -> None:
    _write_fake_catalog(tmp_path)
    rows = batch.classify_catalog_series(tmp_path, loaded_series_ids={"loaded-series"})
    by_id = {r["catalog_id"]: r for r in rows}

    assert by_id["excluded-series"]["readiness"] == "excluded"
    assert by_id["loaded-series"]["readiness"] == "already_loaded"
    assert by_id["video-unready"]["readiness"] == "blocked_video_slides"
    assert by_id["video-ready"]["readiness"] == "ready_video_with_slides"
    assert by_id["Ruxin 羅馬書"]["readiness"] == "skipped_ruxin"
    assert by_id["bible-hermeneutics"]["readiness"] == "ready_audio"
    assert by_id["bible-hermeneutics"]["independent_lectures"] is False
    assert by_id["qa-misc"]["readiness"] == "ready_audio"
    assert by_id["qa-misc"]["independent_lectures"] is True
    assert by_id["unknown-media"]["readiness"] == "blocked_unknown_media"


def test_run_series_batch_checkpoints_and_resumes(tmp_path: Path) -> None:
    _write_fake_catalog(tmp_path)
    state_path = tmp_path / "batch_state.json"
    ran_a: list[tuple[str, bool]] = []

    def fake_phase_a(series_id: str, **kw: Any) -> dict[str, Any]:
        ran_a.append((series_id, bool(kw.get("independent_lectures"))))
        if series_id == "video-ready":
            raise RuntimeError("boom")
        return {"unit_count": 2}

    def fake_phase_b(series_id: str, **kw: Any) -> dict[str, Any]:
        blocked = 1 if series_id == "qa-misc" else 0
        return {
            "unit_count": 2,
            "triage": {
                "ready_for_db_count": 2 - blocked,
                "blocked_count": blocked,
                "systemic_action_recommended": False,
                "report_path": f"/tmp/{series_id}/review_triage.json",
            },
        }

    res1 = batch.run_series_batch(
        data_base_dir=tmp_path,
        state_path=state_path,
        loaded_series_ids={"loaded-series"},
        phase_a_fn=fake_phase_a,
        phase_b_fn=fake_phase_b,
    )
    by_key = {e["series_key"]: e for e in res1["executed"]}
    assert by_key["bible-hermeneutics"]["status"] == "completed_clean"
    assert by_key["qa-misc"]["status"] == "needs_triage"
    assert by_key["video-ready"]["status"] == "failed"
    assert ("qa-misc", True) in ran_a
    assert ("bible-hermeneutics", False) in ran_a

    # Resume: bible-hermeneutics is skipped via checkpoint; qa-misc & video-ready are retried
    ran_a.clear()
    res2 = batch.run_series_batch(
        data_base_dir=tmp_path,
        state_path=state_path,
        loaded_series_ids={"loaded-series"},
        phase_a_fn=fake_phase_a,
        phase_b_fn=fake_phase_b,
    )
    assert "bible-hermeneutics" in res2["skipped_checkpoint"]
    assert all(sid != "bible-hermeneutics" for sid, _ in ran_a)


def test_run_series_pipelined_starts_phase_b_before_all_phase_a_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from backend.pipeline import series_unit_pipeline as sup

    series_id = "pipe-test"
    units_root = tmp_path / "unit_argument_series" / series_id / "units"
    for uid in ("U01", "U02"):
        udir = units_root / uid
        (udir / "fidelity").mkdir(parents=True)
        (udir / "roundtrip").mkdir(parents=True)
        (udir / "unit-manifest.json").write_text("{}", encoding="utf-8")
        (udir / "unit-plan.json").write_text("{}", encoding="utf-8")
        (udir / "unit-argument.json").write_text('{"nodes": {}}', encoding="utf-8")
        (udir / "fidelity" / "prefilter.json").write_text(
            '{"records": 1, "needs_look": []}', encoding="utf-8"
        )

    u01_b_started = threading.Event()
    u02_a_unblocked = threading.Event()

    def fake_run_phase_a(sid: str, **kw: Any) -> dict[str, Any]:
        cb = kw["on_unit_complete"]
        # U01 finishes Phase A immediately and is handed to Phase B
        cb(units_root / "U01")
        # U02's Phase A waits until U01 actually enters Phase B (proves concurrency!)
        assert u01_b_started.wait(timeout=3.0), "Phase B did not start before all Phase A finished!"
        u02_a_unblocked.set()
        cb(units_root / "U02")
        return {"phase": "a", "unit_count": 2, "units": [{"unit_id": "U01"}, {"unit_id": "U02"}]}

    def fake_run_judge(candidate: dict[str, Any], fid_dir: Path, client: Any) -> dict[str, Any]:
        if fid_dir.parent.name == "U01":
            u01_b_started.set()
        return {"records": 1, "findings": []}

    def fake_roundtrip(unit_arg_path: Path, rt_dir: Path, **kw: Any) -> dict[str, Any]:
        diff = {
            "summary_metrics": {"core_units_missing": 0},
            "core_argument_omissions": [],
            "stance_and_logic_distortions": [],
            "non_argument_noise": [],
        }
        (rt_dir / "04_structured_diff_report.json").write_text(json.dumps(diff), encoding="utf-8")
        return diff

    monkeypatch.setattr(sup, "run_phase_a", fake_run_phase_a)
    monkeypatch.setattr(sup.fidelity, "run_judge", fake_run_judge)
    monkeypatch.setattr(sup.roundtrip, "run_verification", fake_roundtrip)

    out = sup.run_series_pipelined(
        series_id,
        data_base_dir=tmp_path,
        gpt_client=object(),
        opus_judge_client=object(),
        opus_attr_client=object(),
        workers=2,
        auto_load=False,
    )
    assert out["pipelined"] is True
    assert u02_a_unblocked.is_set()
    assert out["phase_b"]["unit_count"] == 2
    assert out["phase_b"]["triage"]["ready_for_db_count"] == 2
    assert out["phase_b"]["triage"]["blocked_count"] == 0


def test_fidelity_context_window_centers_on_target_paragraph_for_long_lectures() -> None:
    """Regression (#986 / 聖經與解經（二）U02): long preceding paragraphs must not truncate the node's own paragraph."""
    from backend.pipeline import argument_fidelity as fid
    from backend.pipeline import claim_unit_argument as cua

    long_filler = "前面的長段落內容。" * 400  # ~3600 chars each (> MAX_WORDS across 3 paragraphs)
    target_anchor = "那這種文體要注重想像力、情感，也包括理性。"
    target_followup = "事實上我們的理性在基督徒生活當中有非常重的地位。"
    candidate = {
        "version": "unit_argument_candidate_v1",
        "sentences": [
            {"source_id": "L1", "paragraph": "S0001", "text": long_filler},
            {"source_id": "L1", "paragraph": "S0002", "text": long_filler},
            {"source_id": "L1", "paragraph": "S0003", "text": long_filler},
            {"source_id": "L1", "paragraph": "S0004", "text": target_anchor},
            {"source_id": "L1", "paragraph": "S0004", "text": target_followup},
        ],
        "nodes": {
            "C001": {
                "kind": "claim",
                "statement": "記敘文包括理性；理性在基督徒生活中有非常重要的地位。",
                "at": [4],
            }
        },
        "edges": [],
    }
    rows = fid.records(candidate)
    assert len(rows) == 1
    ctx = rows[0]["context"]
    assert target_anchor in ctx
    assert target_followup in ctx
    assert len(ctx) <= fid.MAX_WORDS + 4  # +4 for optional leading/trailing ……

    # Also verify anti-neutral-question, audience attribution, and generalized structural bridge rules are present
    assert '禁止建為 kind="question"' in cua.SPEAKER_RULE
    assert "聽眾提問／質疑" in cua.SPEAKER_RULE
    assert "多点框架" in cua.GRAPH_PROMPT
    assert "严肃规范性警告" in cua.GRAPH_PROMPT
    assert "连续因果推论链" in cua.GRAPH_PROMPT


def test_agy_subscription_client_supports_png_attachments_via_add_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from backend.pipeline import agy_subscription_client as agy
    from backend.pipeline import series_unit_pipeline as sup

    img = tmp_path / "slide.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    captured_cmd: list[str] = []

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        captured_cmd.extend(cmd)
        out = json.dumps({"status": "SUCCESS", "structured_output": {"ok": True}})
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(agy.subprocess, "run", fake_run)
    client = agy.AgySubscriptionClient(model="gemini-4-neon-high", executable="/usr/bin/true")
    res = client.generate_json(
        "sys", "user", {"type": "object"}, image_paths=[img]
    )
    assert res == {"ok": True}
    assert "--add-dir" in captured_cmd
    assert str(tmp_path.resolve()) in captured_cmd
    assert any(str(img.resolve()) in arg for arg in captured_cmd)
    with_png = {"native_slide_sources": [{"input_form": "original_png"}]}
    assert sup._resolve_unit_review_model("gemini-4-neon-high", with_png) == "gemini-4-neon-high"


def test_housekeeping_greeting_exclusion_and_verified_non_argument_unit() -> None:
    from backend.pipeline import series_unit_pipeline as sup
    from backend.pipeline import series_unit_segmentation as seg

    assert "结语问候" in seg.STEP1_PROMPT
    assert "结语问候/场务段" in seg.STEP2_PROMPT

    empty_fid = {"total_nodes": 0, "faithful": 0, "changed": 0, "added": 0, "findings": []}
    clean_rt = {
        "summary_metrics": {"core_units_missing": 0},
        "core_argument_omissions": [],
        "stance_and_logic_distortions": [],
    }
    clean, _ = sup.unit_is_clean(empty_fid, clean_rt)
    assert clean is False  # Never auto-load 0-node units into PostgreSQL
    assert sup.unit_is_verified_non_argument(empty_fid, clean_rt) is True

    missed_rt = {
        "summary_metrics": {"core_units_missing": 1},
        "core_argument_omissions": [{"severity": "high", "category": "missing_claim"}],
        "stance_and_logic_distortions": [],
    }
    assert sup.unit_is_verified_non_argument(empty_fid, missed_rt) is False



