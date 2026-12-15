"""Rigorous tests for large-unit optimizations (#980):
1. Slide-level & argument-route-level semantic-eval inheritance (multi-window & single-window).
2. Bounded parallel window evaluation with deterministic ordering and isolated client state.
3. Local patch revision mode (strict schema, merge invariants, splitting, rejection, multi-round composition).
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from pathlib import Path

import pytest

from backend.pipeline import (
    chapter_slide_arguments,
    chapter_slide_eval,
    chapter_slide_point_timing,
    chapter_slides,
    chapter_subunit_slides,
)


def _assert_strict_schema(node):
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            assert set(node.get("required", [])) == set(node["properties"].keys()), (
                f"Strict schema mismatch: required={node.get('required')} vs properties={list(node['properties'])}"
            )
            assert node.get("additionalProperties") is False
        for val in node.values():
            _assert_strict_schema(val)
    elif isinstance(node, list):
        for item in node:
            _assert_strict_schema(item)


def _make_subunit_fixture(
    tmp_path: Path,
    *,
    num_slides: int,
    slide_titles: dict[int, str] | None = None,
    argument_plan: list[dict] | None = None,
    argument_bindings: list[dict] | None = None,
) -> tuple[Path, Path]:
    """Create a valid frozen subunit selection + slides JSON pair ready for run_semantic_eval."""
    slide_titles = slide_titles or {}
    pieces = []
    sentences_per_slide = 2
    t = 0.0
    for i in range(num_slides):
        text_parts = []
        for j in range(sentences_per_slide):
            text_parts.append(f"第{i + 1}段第{j + 1}句話。")
        pieces.append({
            "id": f"P{i + 1:03d}",
            "start": t,
            "end": t + 10.0,
            "text": "".join(text_parts),
        })
        t += 10.0
    selection = {
        "passage": "mat-5-1-48",
        "lecture": "test-lecture",
        "pieces": pieces,
        "decisions": [{"id": p["id"], "keep": True} for p in pieces],
    }
    selection_path = tmp_path / "selection.json"
    selection_bytes = json.dumps(selection, ensure_ascii=False).encode("utf-8")
    selection_path.write_bytes(selection_bytes)
    selection_sha = hashlib.sha256(selection_bytes).hexdigest()

    source = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
    slides = []
    pt_plan_points = []
    for i in range(num_slides):
        s_first = source[i * sentences_per_slide]["id"]
        s_last = source[i * sentences_per_slide + sentences_per_slide - 1]["id"]
        slides.append({
            "first": s_first,
            "last": s_last,
            "title": slide_titles.get(i, f"投影片標題 {i + 1}"),
            "points": [
                {"sentence": s_first, "text": f"要點 {i + 1}A", "source": f"C{i + 1:03d}"},
                {"sentence": s_last, "text": f"要點 {i + 1}B", "source": f"C{i + 1:03d}"},
            ],
            "verses": "5:1-2",
            "scriptures": [],
        })
        pt_plan_points.append({
            "slide": s_first, "point": 0, "sentence": s_first,
            "status": "correct", "expected_sentence": s_first, "evidence": "ok",
        })
        pt_plan_points.append({
            "slide": s_first, "point": 1, "sentence": s_last,
            "status": "correct", "expected_sentence": s_last, "evidence": "ok",
        })

    claim_context: dict = {
        "scope": "subunit",
        "schema_version": "chapter-slide-outline-context.v1",
        "claims": [],
    }
    if argument_plan:
        claim_context[chapter_slide_arguments.PLAN_KEY] = argument_plan

    record: dict = {
        "schema_version": "chapter-slides.v1",
        "passage": "mat-5-1-48",
        "lecture": "test-lecture",
        "decisions_sha256": selection_sha,
        "model": "writer-model",
        "slides": slides,
        "raw_slides": copy.deepcopy(slides),
        "claim_context": claim_context,
    }
    record[chapter_slide_point_timing.PLAN_KEY] = chapter_slide_point_timing.make_plan(
        record, source, pt_plan_points, "jev"
    )
    record["point_timing_adjustments"] = record[chapter_slide_point_timing.PLAN_KEY]["adjustments"]
    if argument_bindings is not None:
        record[chapter_slide_arguments.BINDINGS_KEY] = argument_bindings
        record[chapter_slide_arguments.RAW_BINDINGS_KEY] = copy.deepcopy(argument_bindings)

    slide_path = tmp_path / "slides.json"
    slide_path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return slide_path, selection_path


def _pass_all_checks(payload: dict, *, fail: set[tuple[str, str]] | None = None) -> dict:
    fail = fail or set()
    criteria = list(payload["criteria"])
    checks = []
    for slide in payload["slides"]:
        for crit in criteria:
            is_fail = (slide["first"], crit) in fail
            checks.append({
                "slide": slide["first"],
                "criterion": crit,
                "passed": not is_fail,
                "severity": "major" if is_fail else "none",
                "evidence": "failed" if is_fail else "ok",
            })
    for route in payload.get("argument_requirements", []):
        is_fail = (route["conclusion_slide"], route["id"]) in fail
        checks.append({
            "slide": route["conclusion_slide"],
            "criterion": route["id"],
            "passed": not is_fail,
            "severity": "major" if is_fail else "none",
            "evidence": "arg failed" if is_fail else "arg ok",
        })
    return {"checks": checks}


def test_multi_window_slide_level_inheritance_only_reevaluates_changed_slide(tmp_path, monkeypatch):
    """10-slide unit (2 windows: 8 + 2). Window 1 fails S0005; Window 2 passes.
    On A2 only S0005 changes -> Window 2 inherited at window-level, 7 unchanged slides in Window 1
    inherited at slide-level, reviewer ONLY grades [S0005], and verification passes 100%."""
    a1_dir = tmp_path / "attempt-1"
    a2_dir = tmp_path / "attempt-2"
    a1_dir.mkdir()
    a2_dir.mkdir()
    s1, sel1 = _make_subunit_fixture(a1_dir, num_slides=10)
    s2, sel2 = _make_subunit_fixture(a2_dir, num_slides=10, slide_titles={2: "修改後的第3張標題"})

    calls_a1: list[list[str]] = []
    calls_a2: list[list[str]] = []

    class FakeClient:
        model = "reviewer-model"

        def __init__(self, log, fail):
            self.log = log
            self.fail = fail
            self.last_raw_response = None

        def generate_json(self, system, prompt, schema):
            payload = json.loads(prompt)
            graded = [s["first"] for s in payload["slides"]]
            self.log.append(graded)
            ans = _pass_all_checks(payload, fail=self.fail)
            self.last_raw_response = copy.deepcopy(ans)
            return ans

    # Attempt 1: S0005 (index 2) fails faithfulness
    monkeypatch.setattr(
        "backend.pipeline.chapter_exposition.chapter_client",
        lambda model: FakeClient(calls_a1, {("S0005", "faithfulness")}),
    )
    r1_path = a1_dir / "round1.semantic-eval.json"
    r1 = chapter_slide_eval.run_semantic_eval(s1, sel1, r1_path, "reviewer-model", max_workers=2)
    assert len(calls_a1) == 2
    assert len(r1["run"]["slide_fingerprints"]) == 10

    # Attempt 2: Only S0005 changed -> reviewer MUST ONLY receive [S0005] (1 slide, not 8!)
    monkeypatch.setattr(
        "backend.pipeline.chapter_exposition.chapter_client",
        lambda model: FakeClient(calls_a2, set()),
    )
    r2_path = a2_dir / "round1.semantic-eval.json"
    r2 = chapter_slide_eval.run_semantic_eval(
        s2, sel2, r2_path, "reviewer-model", previous_receipt_path=r1_path, max_workers=2
    )
    assert calls_a2 == [["S0005"]], f"Expected only S0005 to be re-evaluated, got {calls_a2}"
    assert "2" in r2["run"]["inherited_windows"]
    assert len(r2["run"]["inherited_slides"]) == 7
    assert "S0005" not in r2["run"]["inherited_slides"]
    # Full verification gate MUST pass with zero errors!
    assert chapter_slide_eval.semantic_eval_problems(s2, sel2, r2_path) == []


def test_single_window_slide_level_inheritance(tmp_path, monkeypatch):
    """4-slide unit (single window). Only slide index 2 (S0005) changes -> inherits 3 slides, grades only S0005."""
    a1_dir = tmp_path / "a1"
    a2_dir = tmp_path / "a2"
    a1_dir.mkdir()
    a2_dir.mkdir()
    s1, sel1 = _make_subunit_fixture(a1_dir, num_slides=4)
    s2, sel2 = _make_subunit_fixture(a2_dir, num_slides=4, slide_titles={2: "修正標題"})

    calls_a2: list[list[str]] = []

    class FakeClient:
        model = "reviewer-model"

        def __init__(self, log, fail):
            self.log = log
            self.fail = fail
            self.last_raw_response = None

        def generate_json(self, system, prompt, schema):
            payload = json.loads(prompt)
            self.log.append([s["first"] for s in payload["slides"]])
            ans = _pass_all_checks(payload, fail=self.fail)
            self.last_raw_response = copy.deepcopy(ans)
            return ans

    monkeypatch.setattr(
        "backend.pipeline.chapter_exposition.chapter_client",
        lambda model: FakeClient([], {("S0005", "coverage")}),
    )
    r1_path = a1_dir / "round1.semantic-eval.json"
    chapter_slide_eval.run_semantic_eval(s1, sel1, r1_path, "reviewer-model")

    monkeypatch.setattr(
        "backend.pipeline.chapter_exposition.chapter_client",
        lambda model: FakeClient(calls_a2, set()),
    )
    r2_path = a2_dir / "round1.semantic-eval.json"
    r2 = chapter_slide_eval.run_semantic_eval(
        s2, sel2, r2_path, "reviewer-model", previous_receipt_path=r1_path
    )
    assert calls_a2 == [["S0005"]]
    assert set(r2["run"]["inherited_slides"]) == {"S0001", "S0003", "S0007"}
    assert chapter_slide_eval.semantic_eval_problems(s2, sel2, r2_path) == []


def test_boundary_shift_invalidates_neighbor_slide_fingerprint(tmp_path):
    """If slide 2 shifts its `first` boundary, slide 1's `next_first` changes -> slide 1 is NOT inherited."""
    a1_dir = tmp_path / "a1"
    a2_dir = tmp_path / "a2"
    a1_dir.mkdir()
    a2_dir.mkdir()
    s1, sel1 = _make_subunit_fixture(a1_dir, num_slides=4)
    rec1 = json.loads(s1.read_text())
    sel = json.loads(sel1.read_text())
    p1 = chapter_slide_eval.semantic_packet(rec1, sel)
    fps1, _ = chapter_slide_eval._packet_fingerprints(p1)

    rec2 = copy.deepcopy(rec1)
    # Shift slide 1's last from S0004 to S0003 and slide 2's first from S0005 to S0004
    rec2["slides"][1]["last"] = "S0003"
    rec2["slides"][1]["points"][1]["sentence"] = "S0003"
    rec2["slides"][2]["first"] = "S0004"
    rec2["slides"][2]["points"][0]["sentence"] = "S0004"
    source2 = chapter_slides.sentences(chapter_slides.kept_pieces(sel))
    pts2 = []
    for sl in rec2["slides"]:
        for idx, pt in enumerate(sl["points"]):
            pts2.append({"slide": sl["first"], "point": idx, "sentence": pt["sentence"],
                         "status": "correct", "expected_sentence": pt["sentence"], "evidence": "ok"})
    rec2[chapter_slide_point_timing.PLAN_KEY] = chapter_slide_point_timing.make_plan(rec2, source2, pts2, "jev")
    rec2["point_timing_adjustments"] = rec2[chapter_slide_point_timing.PLAN_KEY]["adjustments"]
    p2 = chapter_slide_eval.semantic_packet(rec2, sel)
    fps2, _ = chapter_slide_eval._packet_fingerprints(p2)

    assert fps1["S0001"] == fps2["S0001"]  # slide 0 unaffected
    assert fps1["S0003"] != fps2["S0003"]  # slide 1 invalidated
    assert fps1["S0007"] == fps2["S0007"]  # slide 3 unaffected


def test_parallel_window_evaluation_runs_concurrently_and_preserves_order(tmp_path, monkeypatch):
    """17-slide unit (3 windows) runs windows concurrently and preserves deterministic window order."""
    s_path, sel_path = _make_subunit_fixture(tmp_path, num_slides=17)
    lock = threading.Lock()
    active = 0
    max_active = 0

    class SlowFakeClient:
        model = "reviewer-model"

        def __init__(self):
            self.last_raw_response = None

        def generate_json(self, system, prompt, schema):
            nonlocal active, max_active
            payload = json.loads(prompt)
            first_sid = payload["slides"][0]["first"]
            with lock:
                active += 1
                max_active = max(max_active, active)
            # Make window 1 slowest and window 3 fastest to test deterministic ordering!
            delay = 0.15 if first_sid == "S0001" else (0.08 if first_sid == "S0017" else 0.02)
            time.sleep(delay)
            with lock:
                active -= 1
            ans = _pass_all_checks(payload)
            self.last_raw_response = {"structured_output": copy.deepcopy(ans), "window_first": first_sid}
            return ans

    monkeypatch.setattr("backend.pipeline.chapter_exposition.chapter_client", lambda model: SlowFakeClient())
    r_path = tmp_path / "round1.semantic-eval.json"
    receipt = chapter_slide_eval.run_semantic_eval(s_path, sel_path, r_path, "reviewer-model", max_workers=3)

    assert max_active >= 2, f"Expected parallel execution (max_active>=2), got {max_active}"
    window_firsts = [w["window_first"] for w in receipt["run"]["raw_response"]["windows"]]
    assert window_firsts == ["S0001", "S0017", "S0033"]
    assert chapter_slide_eval.semantic_eval_problems(s_path, sel_path, r_path) == []


def test_patch_response_schema_is_openai_strict_compliant():
    ctx_plain = {
        "scope": "subunit",
        "schema_version": "chapter-slide-outline-context.v1",
        "claims": [],
    }
    schema_plain = chapter_slides.patch_response_schema(ctx_plain)
    assert "patched_slides" in schema_plain["properties"]
    assert "slides" not in schema_plain["properties"]
    _assert_strict_schema(schema_plain)

    ctx_with_args = {
        **ctx_plain,
        chapter_slide_arguments.PLAN_KEY: [{"id": "argument-1", "conclusion": "C1"}],
    }
    schema_args = chapter_slides.patch_response_schema(ctx_with_args)
    assert "patched_slides" in schema_args["properties"]
    assert chapter_slide_arguments.BINDINGS_KEY in schema_args["properties"]
    _assert_strict_schema(schema_args)


def test_merge_slide_patch_preserves_untouched_allows_split_and_rejects_out_of_scope():
    prev_slides = [
        {"first": f"S{i * 3 + 1:04d}", "title": f"T{i}", "points": [{"evidence_sentence": f"S{i * 3 + 1:04d}", "text": "a", "source": "C1"}], "verses": "5:1", "scriptures": [], "inline_notes": []}
        for i in range(12)
    ]
    prev_answer = {
        "slides": prev_slides,
        chapter_slide_arguments.BINDINGS_KEY: [
            {"id": "argument-1", "point_sentences": ["S0001"]},
            {"id": "argument-2", "point_sentences": ["S0010"]},
        ],
    }
    sent_order = {f"S{n:04d}": n - 1 for n in range(1, 50)}

    # 1. Clean patch of 2 slides + 1 binding update
    patch = {
        "patched_slides": [
            {**prev_slides[2], "title": "T2-fixed"},
            {**prev_slides[9], "title": "T9-fixed"},
        ],
        chapter_slide_arguments.BINDINGS_KEY: [
            {"id": "argument-2", "point_sentences": ["S0011"]},
        ],
    }
    probs, merged = chapter_slides.merge_slide_patch(prev_answer, patch, ["S0007", "S0028"], sentence_order=sent_order)
    assert probs == []
    assert merged is not None
    assert len(merged["slides"]) == 12
    assert merged["slides"][2]["title"] == "T2-fixed"
    assert merged["slides"][9]["title"] == "T9-fixed"
    for i in range(12):
        if i not in (2, 9):
            assert merged["slides"][i] == prev_slides[i]
    assert merged[chapter_slide_arguments.BINDINGS_KEY] == [
        {"id": "argument-1", "point_sentences": ["S0001"]},
        {"id": "argument-2", "point_sentences": ["S0011"]},
    ]

    # 2. Splitting a failing target slide (S0007 span is S0007..S0009) into S0007 + S0008
    split_patch = {
        "patched_slides": [
            {**prev_slides[2], "first": "S0007", "title": "T2-part1"},
            {**prev_slides[2], "first": "S0008", "title": "T2-part2"},
        ],
    }
    probs2, merged2 = chapter_slides.merge_slide_patch(prev_answer, split_patch, ["S0007"], sentence_order=sent_order)
    assert probs2 == []
    assert merged2 is not None
    assert len(merged2["slides"]) == 13
    assert [s["first"] for s in merged2["slides"][1:5]] == ["S0004", "S0007", "S0008", "S0010"]

    # 3. Rejecting out-of-scope slide (touching S0001 when only S0007 allowed)
    bad_patch = {"patched_slides": [{**prev_slides[0], "title": "sneaky"}]}
    probs3, merged3 = chapter_slides.merge_slide_patch(prev_answer, bad_patch, ["S0007"], sentence_order=sent_order)
    assert merged3 is None
    assert any("不在指定修補範圍內" in p for p in probs3)

    # 4. Rejecting empty patched_slides
    probs4, merged4 = chapter_slides.merge_slide_patch(prev_answer, {"patched_slides": []}, ["S0007"], sentence_order=sent_order)
    assert merged4 is None and probs4


def test_revision_plan_selects_patch_mode_for_large_units_and_composes_across_rounds(tmp_path, monkeypatch):
    """Large unit (12 slides) with 2 failures -> patch mode; small unit (4 slides) -> full mode;
    multi-round (after patch mode in A2 where calls/*/answer.json only holds patched_slides) -> A3 still sees all 12 slides."""
    def _setup_attempt(adir: Path, num_slides: int, failed_sids: list[str], calls_payload: dict):
        (adir / "calls" / "c1").mkdir(parents=True)
        (adir / "calls" / "c1" / "answer.json").write_text(json.dumps(calls_payload, ensure_ascii=False))
        slides_dir = adir / "data" / "chapter_slides" / "mat-5-1-48"
        exp_dir = adir / "data" / "chapter_exposition" / "mat-5-1-48"
        slides_dir.mkdir(parents=True)
        exp_dir.mkdir(parents=True)
        raw_slides = [
            {"first": f"S{i * 2 + 1:04d}", "title": f"T{i}", "points": [], "verses": "5:1", "scriptures": [], "inline_notes": []}
            for i in range(num_slides)
        ]
        (slides_dir / "L.json").write_text(json.dumps({"raw_slides": raw_slides}, ensure_ascii=False))
        (exp_dir / "L.json").write_text("{}")
        checks = [
            {"slide": s["first"], "criterion": "faithfulness", "passed": s["first"] not in failed_sids}
            for s in raw_slides
        ]
        (adir / "round1.semantic-eval.json").write_text(json.dumps({"checks": checks}, ensure_ascii=False))

    # Case A: 12 slides, 2 failed -> patch mode
    a1 = tmp_path / "large_a1"
    _setup_attempt(a1, 12, ["S0005", "S0019"], {"slides": []})
    monkeypatch.setattr(
        chapter_slide_eval,
        "semantic_eval_problems",
        lambda *args, **kwargs: ["S0005 faithfulness: bad", "S0019 coverage: missing"],
    )
    full_suffix, patch_rev = chapter_subunit_slides.revision_plan(a1, "mat-5-1-48")
    assert full_suffix is None
    assert patch_rev is not None
    assert patch_rev["target_slides"] == ["S0005", "S0019"]
    assert len(patch_rev["previous_answer"]["slides"]) == 12
    assert "局部定點修補模式" in patch_rev["prompt_suffix"]

    # Case B: Multi-round composition: A2 used patch mode (calls/*/answer.json only has patched_slides),
    # yet revision_plan(a2) still reconstructs all 12 slides from raw_slides!
    a2 = tmp_path / "large_a2"
    _setup_attempt(a2, 12, ["S0019"], {"patched_slides": [{"first": "S0005", "title": "fixed"}]})
    monkeypatch.setattr(
        chapter_slide_eval,
        "semantic_eval_problems",
        lambda *args, **kwargs: ["S0019 coverage: still missing"],
    )
    full_suffix2, patch_rev2 = chapter_subunit_slides.revision_plan(a2, "mat-5-1-48")
    assert full_suffix2 is None
    assert patch_rev2 is not None
    assert len(patch_rev2["previous_answer"]["slides"]) == 12
    assert patch_rev2["target_slides"] == ["S0019"]

    # Case C: Small unit (5 slides) -> full-unit fallback
    small = tmp_path / "small_a1"
    _setup_attempt(small, 5, ["S0005"], {"slides": []})
    monkeypatch.setattr(
        chapter_slide_eval,
        "semantic_eval_problems",
        lambda *args, **kwargs: ["S0005 faithfulness: bad"],
    )
    full_suffix3, patch_rev3 = chapter_subunit_slides.revision_plan(small, "mat-5-1-48")
    assert patch_rev3 is None
    assert full_suffix3 is not None and "請整份交回" in full_suffix3

    # Case D: >50% slides failed (7/12) -> full-unit fallback
    broad = tmp_path / "broad_a1"
    failed_7 = [f"S{i * 2 + 1:04d}" for i in range(7)]
    _setup_attempt(broad, 12, failed_7, {"slides": []})
    monkeypatch.setattr(
        chapter_slide_eval,
        "semantic_eval_problems",
        lambda *args, **kwargs: [f"{sid} faithfulness: bad" for sid in failed_7],
    )
    full_suffix4, patch_rev4 = chapter_subunit_slides.revision_plan(broad, "mat-5-1-48")
    assert patch_rev4 is None
    assert full_suffix4 is not None


def test_bind_points_subunit_drops_extra_existing_adjacent_point_but_rejects_hallucinated():
    slides = [
        {"first": "S0165", "points": [{"sentence": "S0177", "text": "conclusion"}]},
        {"first": "S0251", "points": [{"sentence": "S0266", "text": "adjacent extra"}]},
        {"first": "S0267", "points": [{"sentence": "S0268", "text": "premise"}]},
    ]
    requirements = [{
        "id": "argument-6",
        "conclusion_slide": "S0165",
        "source_slides": {"S0177": "S0165", "S0268": "S0267"},
    }]
    # Extra real point S0266 on adjacent slide S0251 is cleanly filtered out when spread_ok=True
    bound = chapter_slide_arguments.bind_points(
        requirements,
        slides,
        [{"id": "argument-6", "point_sentences": ["S0177", "S0266", "S0268"]}],
        spread_ok=True,
    )
    assert bound[0]["writer_points"] == ["S0177", "S0268"]

    # Non-existent (hallucinated) sentence ID is still strictly rejected!
    with pytest.raises(ValueError, match="argument-6 must cite existing points"):
        chapter_slide_arguments.bind_points(
            requirements,
            slides,
            [{"id": "argument-6", "point_sentences": ["S0177", "S9999", "S0268"]}],
            spread_ok=True,
        )


def test_point_timing_verbatim_fallback_when_jev_returns_none():
    """1 Cor (5) U08 S0001 regression: near-verbatim match to current sentence must not deadlock unresolved."""
    packet = {
        "slides": [{
            "first": "S0001",
            "last": "S0001",
            "points": [{"sentence": "S0001", "text": "千萬不要輕看神給你的恩賜。"}],
        }],
        "source": [{"id": "S0001", "start": 0.0, "end": 5.0, "text": "所以千萬不要輕視看輕神給你的恩賜。"}],
    }
    results = chapter_slide_point_timing.evaluate_points(
        packet,
        lambda state, batch: {k: "none" for k in batch},
        model="jev",
        max_bytes=50_000,
    )
    assert results[0]["status"] == "correct"
    assert results[0]["expected_sentence"] == "S0001"


def test_point_spans_allows_adjacent_piece_boundary_when_slide_overlaps_source():
    """1 Cor (5) U01 regression: S0827 at end of piece P202 vs C037 S0828-S0835 in P203 on same slide."""
    from backend.pipeline import chapter_slide_claims

    context = {
        "claims": [{
            "claim_id": "C037",
            "statement": "原文說女人頭上有權柄",
            "own_passages": [{"sentences": ["S0830"]}],
            "evidence_steps": [],
        }],
    }
    source_lines = [
        {"id": "S0826", "piece": "P202"},
        {"id": "S0827", "piece": "P202"},
        {"id": "S0828", "piece": "P203"},
        {"id": "S0829", "piece": "P203"},
        {"id": "S0830", "piece": "P203"},
        {"id": "S0831", "piece": "P203"},
    ]
    slides = [{
        "first": "S0826",
        "last": "S0831",
        "title": "為天使表達創造次序",
        "points": [{"sentence": "S0827", "text": "原文說女人頭上有權柄", "source": "C037"}],
    }]
    assert chapter_slide_claims.point_spans(context, slides, source_lines=source_lines) == []


def test_chapter_client_accepts_medium_reasoning_effort_fallback():
    from backend.pipeline import chapter_exposition

    c_high = chapter_exposition.chapter_client("gpt-6.1-sol")
    c_med = chapter_exposition.chapter_client("gpt-6.1-sol", reasoning_effort="medium")
    assert c_high.reasoning_effort == "high"
    assert c_med.reasoning_effort == "medium"


def test_subunit_one_sentence_slide_allows_single_point_without_duplication():
    """2 Cor (2) U06 regression: a 1-sentence subunit slide must allow 1 point instead of forcing duplicate bullets."""
    from backend.tests.test_chapter_slides import CHAPTER

    ctx = {
        "scope": "subunit",
        "schema_version": "chapter-slide-outline-context.v1",
        "claims": [{"claim_id": "N1", "statement": "保羅教導哥林多人如何守聖餐", "own_passages": [{"sentences": ["S0001"]}], "evidence_steps": []}],
    }
    schema = chapter_slides.response_schema(ctx)
    assert schema["properties"]["slides"]["items"]["properties"]["points"]["minItems"] == 1
    _assert_strict_schema(schema)

    kept = [{"id": "P1", "start": 0.0, "end": 5.0, "text": "這是保羅來告訴哥林多人，你們要怎麼來守聖餐。"}]
    raw = [{
        "first": "S0001",
        "title": "守聖餐的教導",
        "points": [{"sentence": "S0001", "text": "保羅教導哥林多人如何守聖餐。", "source": "N1"}],
        "verses": "",
        "scriptures": [],
        "inline_notes": [],
    }]
    problems, _, slides = chapter_slides.checked(raw, kept, CHAPTER, ctx)
    assert problems == []
    assert len(slides) == 1 and len(slides[0]["points"]) == 1


def test_locate_readings_does_not_inject_parallel_verse_before_writer_explicit_anchor():
    """2 Cor (5) U03 S0035 regression: writer explicitly anchored jos-15-19 at S0036 and jdg-1-15 at S0043;
    identical CUV wording at S0038 must NOT inject jdg-1-15 before S0043."""
    from backend.pipeline import chapter_slide_scripture_timing as st

    lines = [
        {"id": "S0035", "text": "再看約書亞記15章19節。"},
        {"id": "S0036", "text": "她說求你賜福給我。"},
        {"id": "S0038", "text": "你既將我安置在南地，求你也給我水泉。"},
        {"id": "S0042", "text": "再看士師記也是一樣。"},
        {"id": "S0043", "text": "求你賜福給我，你既將我安置在南地，求你也給我水泉。"},
    ]
    raw = [{
        "first": "S0035",
        "title": "求賜福與水泉",
        "scriptures": [
            {"ref": "約書亞記 15:19", "sentence": "S0036"},
            {"ref": "士師記 1:15", "sentence": "S0043"},
        ],
    }]
    placed, problems = st.locate_readings(raw, lines, [], lambda *a, **kw: {})
    assert problems == []
    assert {"sentence": "S0036", "slug": "jos-15-19"} in placed
    assert {"sentence": "S0043", "slug": "jdg-1-15"} in placed
    assert not any(p["slug"] == "jdg-1-15" and p["sentence"] < "S0043" for p in placed)


def test_missing_claim_on_full_slide_adds_split_slide_hint():
    """2 Cor (4) U09/U14 regression: when a slide already has MAX_POINTS (6) points and misses a 7th Claim,
    covered_claims must instruct the model to split the slide instead of playing musical chairs."""
    from backend.pipeline import chapter_slide_claims

    claims = [
        {"claim_id": f"C00{i}", "statement": f"論點 {i}", "own_passages": [{"sentences": [f"S000{i}"]}], "evidence_steps": []}
        for i in range(1, 8)
    ]
    ctx = {"claims": claims}
    full_slide = [{
        "first": "S0001",
        "last": "S0007",
        "title": "形態字義與通用希臘文",
        "scriptures": [],
        "points": [{"sentence": f"S000{i}", "text": f"要點 {i}", "source": f"C00{i}"} for i in range(1, 7)],
    }]
    problems = chapter_slide_claims.argument_alignment(ctx, full_slide)
    assert len(problems) == 1
    assert "這一張沒有要點屬於它的 Claim（C007）" in problems[0]
    assert "請將本張拆成兩張投影片" in problems[0]

    # A non-full slide (1 point) gets the normal message without the split-slide suffix.
    small_slide = [{
        "first": "S0001",
        "last": "S0007",
        "title": "短張",
        "scriptures": [],
        "points": [{"sentence": "S0001", "text": "要點 1", "source": "C001"}],
    }]
    small_problems = chapter_slide_claims.argument_alignment({"claims": claims[:2]}, small_slide)
    assert len(small_problems) == 1
    assert "請將本張拆成兩張投影片" not in small_problems[0]


def test_argument_cases_skips_one_slide_when_intervening_nodes_exceed_six():
    """2 Cor (4) U14 regression: 2 leaves 49 sentences apart with 5+ intervening nodes (>6 total)
    must NOT emit a contradictory one_slide constraint."""
    from backend.pipeline import chapter_series_slide_input as si

    sentences = [{"id": f"S{i:04d}", "text": f"句{i}", "start": float(i * 3), "end": float(i * 3 + 2)} for i in range(1, 21)]
    positions = {i: f"S{i:04d}" for i in range(1, 21)}
    nodes = {
        "C005": {"at": [18]},
        "L1": {"at": [1]},
        "L2": {"at": [19]},
        **{f"M{i}": {"at": [i + 2]} for i in range(1, 7)},  # 6 intervening nodes -> 2 + 6 = 8 > 6
    }
    argument = {
        "sentences": sentences,
        "nodes": nodes,
        "edges": [
            {"from_id": "L1", "to_id": "C005", "relation": "supports", "at": [1]},
            {"from_id": "L2", "to_id": "C005", "relation": "supports", "at": [19]},
        ],
    }
    cases = si.list_cases(argument, positions)
    assert not any(c["kind"] == "one_slide" and c["node"] == "C005" for c in cases)

    # Without overcrowding (only 2 leaves, 0 intervening), one_slide IS still emitted.
    clean_arg = {
        "sentences": sentences,
        "nodes": {"C005": {"at": [5]}, "L1": {"at": [1]}, "L2": {"at": [3]}},
        "edges": [
            {"from_id": "L1", "to_id": "C005", "relation": "supports", "at": [1]},
            {"from_id": "L2", "to_id": "C005", "relation": "supports", "at": [3]},
        ],
    }
    clean_cases = si.list_cases(clean_arg, positions)
    assert any(c["kind"] == "one_slide" and c["node"] == "C005" for c in clean_cases)


def test_checked_reports_claim_alignment_alongside_cuv_span_mismatch():
    """2 Cor (4) U09 regression: a CUV inline_note span typo must NOT mask missing_claim_on_slide
    until the next repair call."""
    from backend.tests.test_chapter_slides import CHAPTER

    kept = [{"id": f"P{i}", "start": float(i * 5), "end": float(i * 5 + 4), "text": f"第{i}句。"} for i in range(1, 8)]
    claims = [
        {"claim_id": f"C00{i}", "statement": f"論點 {i}", "own_passages": [{"sentences": [f"S000{i}"]}], "evidence_steps": []}
        for i in range(1, 8)
    ]
    ctx = {
        "scope": "subunit",
        "schema_version": "chapter-slide-outline-context.v1",
        "claims": claims,
    }
    raw = [{
        "first": "S0001",
        "title": "命令的用例與三一真神",
        "verses": "",
        "scriptures": [{"ref": "馬太福音 28:19", "sentence": "S0001"}],
        "inline_notes": [{
            "scripture": "mat-28-19",
            "verse": 19,
            "span": "名",  # ambiguous in CUV mat-28-19 -> triggers span mismatch
            "original": "ὄνομα",
            "reading": "",
            "explanation": "單數",
            "sentence": "S0001",
        }],
        "points": [{"sentence": f"S000{i}", "text": f"要點 {i}。", "source": f"C00{i}"} for i in range(1, 7)],
    }]
    problems, _, _ = chapter_slides.checked(raw, kept, CHAPTER, ctx)
    assert any("無法在和合本 mat-28-19" in p for p in problems)
    assert any("這一張沒有要點屬於它的 Claim（C007）" in p and "請將本張拆成兩張投影片" in p for p in problems)


def test_argument_plan_auto_includes_valid_conclusion_sentence_in_source_sentences():
    """1 Tim (1) U12 regression: planner gave conclusion_sentence S0078 with source_sentences
    [S0033, S0077, S0080] (omitting S0078). Valid conclusion_sentence must be inserted in order."""
    from backend.pipeline import chapter_slide_arguments as args_mod

    source = [
        {"id": "S0033", "text": "偶像算不得什麼。"},
        {"id": "S0077", "text": "沒有參與祭偶像就可以吃。"},
        {"id": "S0078", "text": "但叫別人跌倒就不可吃。"},
        {"id": "S0080", "text": "這是吃祭物的界線。"},
    ]
    routes = [{
        "reason": "偶像算不得什麼，但不可叫人跌倒。",
        "inference": "吃祭物受不參與祭偶像與不絆倒人限制。",
        "conclusion": "不參與祭偶像且不叫人跌倒就可以吃。",
        "conclusion_sentence": "S0078",
        "source_sentences": ["S0033", "S0077", "S0080"],
    }]
    validated = args_mod.validate(routes, source)
    assert len(validated) == 1
    assert validated[0]["source_sentences"] == ["S0033", "S0077", "S0078", "S0080"]
    assert validated[0]["conclusion_sentence"] == "S0078"

    # A hallucinated conclusion_sentence outside source_ids must still fail.
    bad = [{**routes[0], "conclusion_sentence": "S9999"}]
    with pytest.raises(ValueError, match="outside its source or lacks its conclusion anchor"):
        args_mod.validate(bad, source)


def test_argument_alignment_counts_evidence_step_anchors_for_claim_coverage():
    """1 Tim (1) U11 regression: N2 read at S0003 is qualified by C006 via edge-10 at S0057-S0063;
    when Slide 3 covers C006/N2, argument_alignment must NOT reject Slide 1 for missing N2."""
    from backend.pipeline import chapter_slide_claims

    ctx = {
        "claims": [
            {
                "claim_id": "N2",
                "statement": "讀出提前1:19：常存信心和無愧的良心",
                "stated": "S0003",
                "own_passages": [{"sentences": ["S0003", "S0004"]}],
                "evidence_steps": [{
                    "evidence_step_id": "edge-10",
                    "step_type": "qualifies",
                    "source_node_id": "C006",
                    "statement": "和合本譯作無愧的良心，原文是良善的良心",
                    "anchors": [{"sentences": ["S0003", "S0057", "S0063"]}],
                }],
            },
            {
                "claim_id": "C006",
                "statement": "提前1:19是良善的良心，在信心上如同船破壞",
                "stated": "S0060",
                "own_passages": [{"sentences": ["S0057", "S0060", "S0063"]}],
                "evidence_steps": [],
            },
        ]
    }
    slides = [
        {"first": "S0001", "last": "S0034", "title": "託付與命令", "scriptures": [], "points": []},
        {"first": "S0054", "last": "S0074", "title": "信心與良善的良心", "scriptures": [],
         "points": [{"sentence": "S0060", "text": "原文是良善的良心", "source": "C006"},
                    {"sentence": "S0063", "text": "丟棄良心是在信心上船破壞", "source": "N2"}]},
    ]
    assert chapter_slide_claims.argument_alignment(ctx, slides) == []


def test_point_timing_overrides_jev_hallucination_on_near_verbatim_anchor():
    """1 Tim (4) U02 S0001 regression: when the anchored sentence S0001 is a near-verbatim match
    (>=0.55 CJK bigram overlap) and Jev hallucinates an unrelated occupied sentence S0011 (0% overlap),
    point timing must keep S0001 as correct instead of deadlocking."""
    from backend.pipeline import chapter_slide_point_timing as pt

    lines = [
        {"id": "S0001", "start": 0.0, "text": "所以要看到聖經的可信度，從不同的來源來完全一樣完全一致。"},
        {"id": "S0011", "start": 69.37, "text": "所以教會有犯罪的人，如果長老犯罪做不應該做的事，只要有足夠的證據，應該處理。"},
    ]
    slides = [{
        "first": "S0001",
        "last": "S0011",
        "title": "控告長老的原則",
        "points": [
            {"sentence": "S0001", "text": "不同來源的內容完全一致，顯出聖經的可信度。"},
            {"sentence": "S0011", "text": "為維護教會潔淨，長老犯罪若證據足夠，也應處理。"},
        ],
    }]

    def fake_ask(state, questions):
        # Jev hallucinates S0011 for point 0 and misses S0001.
        out = {}
        for k in questions:
            if k == "0:whole:S0011" or k == "1:whole:S0011":
                out[k] = "full"
            else:
                out[k] = "none"
        return out

    results = pt.evaluate_points({"slides": slides, "source": lines}, fake_ask, model="test", max_bytes=100000)
    assert results[0]["status"] == "correct"
    assert results[0]["expected_sentence"] == "S0001"
    assert results[1]["status"] == "correct"


def test_grammar_words_accepts_verb_and_noun_points_when_original_triggered():
    """Ruxin John (14) U24 S0016 regression: _EXPLAINS_ORIGINAL triggers on 動詞/名詞+希臘文,
    so _GRAMMAR_WORDS must also accept slides whose points explicitly explain 動詞/名詞/詞形."""
    from backend.pipeline import chapter_slide_eval

    kept = [{"id": "P1", "start": 0.0, "end": 5.0, "text": "那，第四個詞動詞名詞是這些啊有人談到希臘文有這個四個詞。"}]
    slides = [{
        "first": "S0001",
        "last": "S0001",
        "title": "四種愛詞與流行等級說",
        "scriptures": [],
        "inline_notes": [],
        "points": [{"sentence": "S0001", "text": "動詞 agapao、名詞 agape，是同一愛詞的兩種詞形。"}],
    }]
    res = chapter_slide_eval.evaluate(slides, kept, candidates=())
    assert res["problems"] == []
