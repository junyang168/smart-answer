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
