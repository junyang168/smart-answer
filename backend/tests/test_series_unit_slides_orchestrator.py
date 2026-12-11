from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time

import pytest

from backend.pipeline import chapter_slide_eval as slide_eval
from backend.pipeline import series_unit_slides_orchestrator as orch


def _sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _make_series_fixture(tmp_path: Path) -> tuple[Path, dict]:
    """Create a 3-unit series (U01 single, U02 cross-lecture 2 recs, U03 single)."""
    series_dir = tmp_path / "series"
    series_dir.mkdir()
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()

    def write_lecture(name: str, text: str) -> tuple[Path, str, str]:
        p = scripts_dir / f"{name}.json"
        doc = {"script": [{"index": 1, "start_time": 0.0, "end_time": 20.0, "text": text}]}
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        p.write_bytes(raw)
        from backend.pipeline.source_projection import project_script

        proj = project_script(doc["script"])
        return p, _sha_bytes(raw), proj.body_sha256

    l1_p, l1_sha, l1_bsha = write_lecture("L1", "第一講馬太五章論述。")
    l2_p, l2_sha, l2_bsha = write_lecture("L2", "第二講馬太八章接續。")

    seg = {
        "version": "series_unit_segmentation_v1",
        "series": "test-series",
        "sources": [
            {"lecture": "L1", "source_id": "L1", "file": str(l1_p), "sha256": l1_sha, "body_sha256": l1_bsha},
            {"lecture": "L2", "source_id": "L2", "file": str(l2_p), "sha256": l2_sha, "body_sha256": l2_bsha},
        ],
        "units": [
            {"unit_id": "U01", "title": "單元一", "passage": "太5:1-12", "cross_lecture": False, "ranges": ["L1-S0001"]},
            {"unit_id": "U02", "title": "跨堂單元", "passage": "太8:1-17", "cross_lecture": True, "ranges": ["L1-S0001", "L2-S0001"]},
            {"unit_id": "U03", "title": "單元三", "passage": "太15:1-20", "cross_lecture": False, "ranges": ["L2-S0001"]},
        ],
        "non_argument_paragraphs": [],
    }
    (series_dir / "segmentation.json").write_text(json.dumps(seg, ensure_ascii=False), encoding="utf-8")

    def write_unit_arg(uid: str, sources_info: list[tuple[str, str, str, str]]) -> None:
        udir = series_dir / "units" / uid
        udir.mkdir(parents=True)
        sents = []
        srcs = []
        for idx, (sid, fsha, bsha, text) in enumerate(sources_info, 1):
            srcs.append({"source_id": sid, "file_sha256": fsha, "body_sha256": bsha})
            sents.append({
                "sentence_id": f"S0001-{idx}",
                "source_id": sid,
                "paragraph": "S0001",
                "text": text,
                "time": "00:00",
                "start": 0,
                "end": len(text),
                "modality": "spoken",
            })
        payload = {
            "version": "unit_argument_candidate_v1",
            "sources": srcs,
            "sentences": sents,
            "nodes": {"C001": {"kind": "claim", "statement": f"{uid}主張", "at": [1]}},
            "edges": [],
            "question_states": [],
            "gaps": [],
        }
        (udir / "unit-argument.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    write_unit_arg("U01", [("L1", l1_sha, l1_bsha, "第一講馬太五章論述。")])
    write_unit_arg("U02", [("L1", l1_sha, l1_bsha, "第一講馬太五章論述。"), ("L2", l2_sha, l2_bsha, "第二講馬太八章接續。")])
    write_unit_arg("U03", [("L2", l2_sha, l2_bsha, "第二講馬太八章接續。")])

    config = {
        "series": "test-series",
        "series_dir": str(series_dir),
        "data_dir": str(tmp_path),
        "units": {
            "U01": {"chapter": "mat-5-1-48", "position": "first"},
            "U03": {"chapter": "mat-15-1-39"},
        },
    }
    return series_dir, config


def _write_fake_run_dir(
    out_dir: Path,
    passage: str,
    selection: dict,
    context: dict,
    *,
    checks: list[dict],
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    lecture = selection["lecture"]
    sel_path = out_dir / "data" / "chapter_exposition" / passage / f"{lecture}.json"
    sel_path.parent.mkdir(parents=True, exist_ok=True)
    sel_path.write_text(json.dumps(selection, ensure_ascii=False), encoding="utf-8")
    slides_path = out_dir / "data" / "chapter_slides" / passage / f"{lecture}.json"
    slides_path.parent.mkdir(parents=True, exist_ok=True)
    slides_path.write_text(json.dumps({"lecture": lecture, "slides": [{"first": "S0001"}]}, ensure_ascii=False), encoding="utf-8")
    (out_dir / "claims-context.json").write_text(json.dumps(context, ensure_ascii=False), encoding="utf-8")
    receipt_path = out_dir / "round1.semantic-eval.json"
    receipt_path.write_text(json.dumps({"checks": checks}, ensure_ascii=False), encoding="utf-8")
    return receipt_path


def test_workers_cap_rejects_above_three(tmp_path):
    _, config = _make_series_fixture(tmp_path)
    with pytest.raises(ValueError, match="between 1 and 3"):
        orch.orchestrate(config, run_root=tmp_path / "run", workers=4)
    with pytest.raises(ValueError, match="between 1 and 3"):
        orch.orchestrate(config, run_root=tmp_path / "run", workers=0)


def test_severity_routing_minor_revises_once_and_major_goes_to_needs_rca(tmp_path, monkeypatch):
    _, config = _make_series_fixture(tmp_path)
    config["only_units"] = ["U01", "U03"]
    run_root = tmp_path / "run"

    # Stub semantic_eval_problems / semantic_eval_findings to inspect checks in fake receipt
    def fake_problems(slides_path, selection_path, receipt_path, **kwargs):
        data = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
        return [f"{c['slide']} {c['criterion']}: {c['evidence']}" for c in data["checks"] if not c["passed"]]

    monkeypatch.setattr(slide_eval, "semantic_eval_problems", fake_problems)

    calls = []

    def fake_run(data_root, passage, sub_id, out, *, prepared=None, revise_from=None, **kwargs):
        selection, context = prepared
        calls.append((sub_id, out.name, revise_from is not None))
        if sub_id == "U01":
            # U01: first attempt has only minor finding -> should auto-revise ONCE and pass
            if revise_from is None:
                _write_fake_run_dir(
                    out, passage, selection, context,
                    checks=[{"slide": "S0001", "criterion": "coverage", "passed": False, "severity": "minor", "evidence": "措辭可再精簡"}],
                )
                return {"sub_unit": sub_id, "status": "unresolved", "problems": ["S0001 coverage: 措辭可再精簡"]}
            receipt = _write_fake_run_dir(
                out, passage, selection, context,
                checks=[{"slide": "S0001", "criterion": "coverage", "passed": True, "severity": "none", "evidence": "ok"}],
            )
            return {"sub_unit": sub_id, "status": "passed", "receipt": str(receipt)}
        else:
            # U03: first attempt has major finding -> MUST NOT auto-revise, goes directly to needs_rca
            _write_fake_run_dir(
                out, passage, selection, context,
                checks=[{"slide": "S0001", "criterion": "faithfulness", "passed": False, "severity": "major", "evidence": "立場歸屬錯誤"}],
            )
            return {"sub_unit": sub_id, "status": "unresolved", "problems": ["S0001 faithfulness: 立場歸屬錯誤"]}

    rc, summary = orch.orchestrate(config, run_root=run_root, do_run=True, run_fn=fake_run)
    assert rc == 1
    assert summary["all_passed"] is False
    # U01 ran attempt-1 then attempt-2-revise; U03 ran ONLY attempt-1 (zero revisions!)
    assert ("U01", "attempt-1", False) in calls
    assert ("U01", "attempt-2-revise", True) in calls
    assert [c for c in calls if c[0] == "U03"] == [("U03", "attempt-1", False)]

    state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
    assert state["units"]["U01"]["recordings"]["L1"]["status"] == "passed"
    assert state["units"]["U03"]["recordings"]["L2"]["status"] == "needs_rca"
    report = (run_root / "report.md").read_text(encoding="utf-8")
    assert "needs_rca" in report and "立場歸屬錯誤" in report


def test_cross_lecture_all_or_nothing_staging_and_stale_argument_invalidation(tmp_path, monkeypatch):
    series_dir, config = _make_series_fixture(tmp_path)
    config["only_units"] = ["U02", "U03"]
    run_root = tmp_path / "run"

    def fake_problems(slides_path, selection_path, receipt_path, **kwargs):
        data = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
        return [f"{c['slide']} {c['criterion']}: {c['evidence']}" for c in data["checks"] if not c["passed"]]

    monkeypatch.setattr(slide_eval, "semantic_eval_problems", fake_problems)

    def fake_run(data_root, passage, sub_id, out, *, prepared=None, revise_from=None, **kwargs):
        selection, context = prepared
        # U02 L1 passes, U02 L2 fails major; U03 passes
        if sub_id == "U02" and selection["lecture"] == "L2":
            _write_fake_run_dir(
                out, passage, selection, context,
                checks=[{"slide": "S0001", "criterion": "faithfulness", "passed": False, "severity": "major", "evidence": "跨堂缺前提"}],
            )
            return {"sub_unit": sub_id, "status": "unresolved", "problems": ["S0001 faithfulness: 跨堂缺前提"]}
        receipt = _write_fake_run_dir(
            out, passage, selection, context,
            checks=[{"slide": "S0001", "criterion": "faithfulness", "passed": True, "severity": "none", "evidence": "ok"}],
        )
        return {"sub_unit": sub_id, "status": "passed", "receipt": str(receipt)}

    staged_units = []

    def fake_stage(data_root, passage, unit_id, run_dirs, *, as_chapter=None):
        staged_units.append((unit_id, passage, as_chapter, len(run_dirs)))
        return {"status": "preview", "sub_unit": unit_id, "version": "v1", "href": f"/preview/{unit_id}"}

    rc, _ = orch.orchestrate(
        config, run_root=run_root, do_run=True, do_stage=True, run_fn=fake_run, stage_fn=fake_stage
    )
    assert rc == 1
    # U02 only partially passed -> MUST NOT be staged; U03 passed -> staged!
    assert [u[0] for u in staged_units] == ["U03"]

    # Now mutate U03's unit-argument.json -> plan must detect stale_argument and schedule U03 for re-run!
    u3_arg_path = series_dir / "units" / "U03" / "unit-argument.json"
    u3_arg = json.loads(u3_arg_path.read_text(encoding="utf-8"))
    u3_arg["nodes"]["C001"]["statement"] = "U03更新後主張"
    u3_arg_path.write_text(json.dumps(u3_arg, ensure_ascii=False), encoding="utf-8")

    plan = orch.plan_series(config, run_root=run_root)
    u3_plan = next(u for u in plan["units"] if u["unit_id"] == "U03")
    assert u3_plan["recordings"][0]["status"] == "stale_argument"
    assert plan["stale_count"] == 1


def test_parallel_three_workers_thread_safe_and_quota_interrupt(tmp_path, monkeypatch):
    _, config = _make_series_fixture(tmp_path)
    run_root = tmp_path / "run"

    def fake_problems(slides_path, selection_path, receipt_path, **kwargs):
        data = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
        return [f"{c['slide']} {c['criterion']}: {c['evidence']}" for c in data["checks"] if not c["passed"]]

    monkeypatch.setattr(slide_eval, "semantic_eval_problems", fake_problems)

    active = {"n": 0, "max": 0}
    lock = threading.Lock()

    def fake_run(data_root, passage, sub_id, out, *, prepared=None, revise_from=None, **kwargs):
        selection, context = prepared
        with lock:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
        time.sleep(0.05)
        with lock:
            active["n"] -= 1
        receipt = _write_fake_run_dir(
            out, passage, selection, context,
            checks=[{"slide": "S0001", "criterion": "coverage", "passed": True, "severity": "none", "evidence": "ok"}],
        )
        return {"sub_unit": sub_id, "status": "passed", "receipt": str(receipt)}

    rc, summary = orch.orchestrate(config, run_root=run_root, workers=3, do_run=True, run_fn=fake_run)
    assert rc == 0
    assert summary["all_passed"] is True
    assert active["max"] >= 2  # actually ran units in parallel
    state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
    assert len(state["units"]) == 3


def test_auto_infer_chapters_and_series_dir_cli_without_config(tmp_path):
    series_dir, _ = _make_series_fixture(tmp_path)
    seg_path = series_dir / "segmentation.json"
    seg = json.loads(seg_path.read_text(encoding="utf-8"))
    # Leading non-Matthew unit, middle unconfigured Matthew unit (太17), trailing topical unit
    seg["units"][0]["passage"] = "神國、永生與得救"
    seg["units"][1]["passage"] = "路9:28–31；太17:3–5"
    seg["units"][2]["passage"] = "無特定主解經文"
    seg_path.write_text(json.dumps(seg, ensure_ascii=False, indent=2), encoding="utf-8")

    # Dry-run via --series-dir with no slides-config.json
    rc = orch.main(["--series-dir", str(series_dir), "--run-root", str(tmp_path / "run")])
    assert rc == 1  # pending units not run yet
    plan = orch.plan_series({"series": series_dir.name, "series_dir": str(series_dir)}, run_root=tmp_path / "run")
    assert [u["as_chapter"] for u in plan["units"]] == ["mat-17-1-27", "mat-17-1-27", "mat-17-1-27"]


def test_chapter_for_passage_handles_bare_chapter_with_parenthetical_subtitle():
    assert orch._chapter_for_passage("羅11（揀選專題引言）") == "rom-11-1-36"
    assert orch._chapter_for_passage("羅11（揀選專題引言）", preferred_book="rom") == "rom-11-1-36"


def test_detect_repeated_attempt_findings_flags_consecutive_deadlock(tmp_path):
    udir = tmp_path / "U04"
    for n in (1, 2, 3):
        adir = udir / f"attempt-{n}"
        adir.mkdir(parents=True)
        checks = [
            {"slide": "S0187", "criterion": "timing", "passed": False, "severity": "major",
             "evidence": "S0198 出現太晚 6.19 秒，應綁 S0197"},
        ]
        if n == 1:
            checks.append({"slide": "S0124", "criterion": "faithfulness", "passed": False, "severity": "minor",
                           "evidence": "fixed in attempt-2"})
        (adir / "round1.semantic-eval.json").write_text(json.dumps({"checks": checks}, ensure_ascii=False))

    alerts = orch._detect_repeated_attempt_findings(str(udir / "attempt-3"))
    assert len(alerts) == 1
    assert alerts[0]["slide"] == "S0187"
    assert alerts[0]["criterion"] == "timing"
    assert alerts[0]["streak"] == 3
    assert alerts[0]["attempts"] == ["attempt-1", "attempt-2", "attempt-3"]
