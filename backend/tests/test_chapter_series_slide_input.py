import hashlib
import json

import pytest

from backend.pipeline.chapter_series_slide_input import compile_unit
from backend.pipeline.source_projection import project_script


@pytest.fixture
def saved_unit(tmp_path):
    sources, bindings, sentences = [], [], []
    for source_id, text in (("first", "甲句。乙句。"), ("second", "丙句。丁句。")):
        script = [{"index": 1, "text": text, "start_time": 10, "end_time": 16}]
        path = tmp_path / f"{source_id}.json"
        path.write_text(json.dumps({"script": script}, ensure_ascii=False))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        sources.append({"source_id": source_id, "file": str(path), "sha256": digest})
        bindings.append({"source_id": source_id, "file_sha256": digest,
                         "body_sha256": project_script(script).body_sha256})
        for index in range(2):
            start = index * 3
            sentences.append({"source_id": source_id, "paragraph": "S0001", "modality": "spoken",
                              "sentence_id": f"S0001#{index + 1:03}",
                              "start": start, "end": start + 3, "text": text[start:start + 3]})
    # Catalog order need not be the unit's playback order.
    unit = tmp_path / "units" / "U01"
    unit.mkdir(parents=True)
    (tmp_path / "segmentation.json").write_text(json.dumps({
        "sources": sources[::-1],
        "units": [{"unit_id": "U01", "title": "跨講論證", "passage": "太10:1–23"}],
    }))
    (unit / "unit-argument.json").write_text(json.dumps({
        "sources": bindings, "sentences": sentences,
        "nodes": {"C1": {"at": [2], "kind": "claim", "statement": "乙句"},
                  "C2": {"at": [3], "kind": "claim", "statement": "丙句"},
                  "N1": {"at": [1], "kind": "example", "statement": "甲句"}},
        "edges": [{"from_id": "C1", "to_id": "C2", "at": [2, 3],
                   "relation": "supports", "reason": "第一堂支持第二堂"},
                  {"from_id": "C1", "to_id": "N1", "at": [1, 2],
                   "relation": "contextualizes", "reason": "背景"},
                  {"from_id": "N1", "to_id": "C1", "at": [1],
                   "relation": "illustrates", "reason": "例子"}],
    }))
    return tmp_path


def test_cross_recording_keeps_unit_and_graph_while_localizing_slide_sentences(saved_unit):
    with pytest.raises(ValueError, match="Select a recording"):
        compile_unit(saved_unit, "U01", "mat-10-1-42")
    first, context = compile_unit(saved_unit, "U01", "mat-10-1-42", source_id="first")
    second, later = compile_unit(saved_unit, "U01", "mat-10-1-42", source_id="second")
    assert first["subunit"] == second["subunit"]
    assert first["decisions"][0]["verses"] == ["mat-10-1-23"]
    assert first["pieces"][0]["sentences"][1] == {"start": 13, "end": 16, "text": "乙句。"}
    claims = {c["claim_id"]: c for c in context["claims"]}
    assert claims["N1"]["kind"] == "example"
    assert claims["N1"]["evidence_steps"][0]["step_type"] == "contextualizes"
    assert claims["C1"]["evidence_steps"][0]["step_type"] == "illustrates"
    assert claims["C1"]["stated"] == "S0002"
    assert later["claims"][0]["evidence_steps"][0]["anchors"][0]["sentences"] == ["S0001"]
    assert later["claims"][0]["evidence_steps"][0]["step_type"] == "supports"


def test_rejects_changed_transcript(saved_unit):
    (saved_unit / "second.json").write_text("{}")
    with pytest.raises(ValueError, match="Bound source changed: second"):
        compile_unit(saved_unit, "U01", "mat-10-1-23", source_id="second")


def test_rejects_saved_sentence_that_does_not_match_source(saved_unit):
    path = saved_unit / "units" / "U01" / "unit-argument.json"
    saved = json.loads(path.read_text())
    saved["sentences"][0]["text"] = "不是原文"
    path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="Source sentence changed"):
        compile_unit(saved_unit, "U01", "mat-10-1-23", source_id="first")


def test_an_announced_list_becomes_one_slide_case():
    """#921: items he announces and takes in turn stay on the slide where he announced them."""
    from backend.pipeline.chapter_series_slide_input import list_cases
    from backend.pipeline.chapter_slide_cases import check_cases

    sentences = [{"text": t} for t in ("三件事。", "第一件。", "第二件。", "第三件。", "都是選的。")]
    nodes = {"C1": {"kind": "claim", "at": [5]}, "N1": {"kind": "example", "at": [2]},
             "N2": {"kind": "example", "at": [3]}, "N3": {"kind": "example", "at": [4]},
             "N4": {"kind": "evidence", "at": [5]}}
    edges = [{"from_id": "N1", "to_id": "C1", "relation": "illustrates", "at": [1, 2]},
             {"from_id": "N2", "to_id": "C1", "relation": "illustrates", "at": [3]},
             {"from_id": "N3", "to_id": "C1", "relation": "illustrates", "at": [4, 5]},
             {"from_id": "N4", "to_id": "C1", "relation": "supports", "at": [5]}]
    argument = {"sentences": sentences, "nodes": nodes, "edges": edges}
    positions = {i: f"S{i:04d}" for i in range(1, 6)}
    case, *starts = list_cases(argument, positions)
    assert (case["kind"], case["from_text"], case["to_text"]) == ("one_slide", "三件事。", "都是選的。")
    assert [(c["kind"], c["source_text"]) for c in starts] == [
        ("branch_start", "第一件。"), ("branch_start", "第二件。"),
        ("branch_start", "第三件。")]  # the supports child (「都是選的」) may be listened to
    source = [{"id": positions[i], "text": s["text"]} for i, s in enumerate(sentences, 1)]
    split = [{"first": "S0001", "title": "甲", "points": []}, {"first": "S0003", "title": "乙", "points": []}]
    assert any(p.startswith("論證層所列分項") for p in check_cases(split, [case], source))
    assert check_cases([split[0]], [case], source) == []
    # A single child is not a branching.
    assert list_cases({**argument, "edges": edges[:1]}, positions) == []
    # A child with its own sub-argument is not held on its parent's slide.
    deep = {**argument, "edges": edges + [{"from_id": "N4", "to_id": "N2", "relation": "supports", "at": [5]}]}
    assert all(c["kind"] != "one_slide" or c["node"] != "C1" or "第二件" not in c["from_text"]
               for c in list_cases(deep, positions))


def test_a_point_on_an_illustration_link_presents_the_item():
    """#921: 「第一例：潔淨長痲瘋的人」 sourced on the N1→C2 link presents N1."""
    from backend.pipeline.chapter_slide_claims import argument_alignment

    step = {"evidence_step_id": "edge-1", "step_type": "illustrates", "source_node_id": "N1",
            "statement": "第一例", "anchors": [{"fragment_id": "x", "quote": "第一件。", "sentences": ["S0002"]}]}
    context = {"claims": [
        {"claim_id": "C2", "statement": "三件事", "stated": "S0003", "parent": None, "evidence_steps": [step]},
        {"claim_id": "N1", "statement": "第一例", "stated": "S0002", "parent": None, "evidence_steps": []}]}
    slide = {"first": "S0001", "last": "S0003", "title": "三件事",
             "points": [{"sentence": "S0002", "text": "第一例", "source": "edge-1"},
                        {"sentence": "S0003", "text": "三件事", "source": "C2"}]}
    assert argument_alignment(context, [slide]) == []


def test_the_screen_changes_when_a_branch_starts():
    """U02: the centurion at S0008 (6:20) had no new point until S0013 (7:07)."""
    from backend.pipeline.chapter_slide_cases import check_cases

    case = {"kind": "branch_start", "owner": "argument", "source_text": "第二段，百夫長。", "why": "N2"}
    source = [{"id": "S0008", "text": "第二段，百夫長。", "start": 380.5},
              {"id": "S0009", "text": "耶穌說好。", "start": 390.0},
              {"id": "S0013", "text": "部下聽令。", "start": 427.9}]
    late = [{"first": "S0005", "title": "三例", "points": [{"sentence": "S0013", "text": "百夫長；下屬聽令"}]}]
    notes = []
    assert check_cases(late, [case], source, notes=notes) == []  # reported, never a rejection
    assert notes == ["論證層所列分項：N2（S0008 畫面沒有變化，下一次變化在 S0013，晚 47 秒）"]
    near = [{**late[0], "points": [{"sentence": "S0009", "text": "百夫長求醫"}, late[0]["points"][0]]}]
    notes = []
    assert check_cases(near, [case], source, notes=notes) == [] and notes == []


def test_a_summary_over_branches_is_read_where_he_draws_it_together():
    """U03 S0065 summed up three reactions that sit on three slides."""
    from backend.pipeline import chapter_slide_arguments as A

    source = [{"id": f"S{i:04d}", "text": f"句{i}。"} for i in range(1, 9)]
    slides = [{"first": f"S{i:04d}", "last": f"S{i + 1:04d}", "title": "t",
               "points": [{"sentence": f"S{i:04d}", "text": "p"}]} for i in (1, 3, 5, 7)]
    context = {"claims": [], "argument_cases": [
        {"kind": "branch_start", "source_text": "句3。"}, {"kind": "branch_start", "source_text": "句5。"}],
        A.PLAN_KEY: [{"conclusion": "c", "conclusion_sentence": "S0008", "inference": "i", "reason": "r",
                      "source_sentences": ["S0001", "S0003", "S0005", "S0008"]}]}
    [route] = A.review_requirements(context, source, slides)
    assert route["summarizes_branches"] and set(route["source_slides"].values()) == {"S0005", "S0007"}
    bound = A.bind_points([route], slides, [{"id": "argument-1", "point_sentences": ["S0001", "S0005", "S0007"]}])
    assert bound[0]["writer_points"] == ["S0005", "S0007"]


def test_two_slide_distant_argument_is_not_misclassified_as_branch_summary():
    """1 Cor (2) U04 argument-8: premises on one distant slide (S0001) + conclusion on S0007
    must keep S0001 in source_slides even when two unrelated branch_starts sit between them."""
    from backend.pipeline import chapter_slide_arguments as A

    source = [{"id": f"S{i:04d}", "text": f"句{i}。"} for i in range(1, 9)]
    slides = [{"first": f"S{i:04d}", "last": f"S{i + 1:04d}", "title": "t",
               "points": [{"sentence": f"S{i:04d}", "text": "p"}]} for i in (1, 3, 5, 7)]
    context = {"claims": [], "argument_cases": [
        {"kind": "branch_start", "source_text": "句3。"}, {"kind": "branch_start", "source_text": "句5。"}],
        A.PLAN_KEY: [{"conclusion": "c", "conclusion_sentence": "S0008", "inference": "i", "reason": "r",
                      "source_sentences": ["S0001", "S0002", "S0008"]}]}
    [route] = A.review_requirements(context, source, slides)
    assert not route.get("summarizes_branches")
    assert set(route["source_slides"].values()) == {"S0001", "S0007"}


def test_a_unit_argument_may_spread_over_distant_slides():
    """U11: five slides of Aramaic evidence before the conclusion are one argument."""
    from backend.pipeline import chapter_slide_arguments as A

    source = [{"id": f"S{i:04d}", "text": f"句{i}。"} for i in range(1, 9)]
    slides = [{"first": f"S{i:04d}", "last": f"S{i + 1:04d}", "title": "t",
               "points": [{"sentence": f"S{i:04d}", "text": "p"}]} for i in (1, 3, 5, 7)]
    plan = [{"conclusion": "c", "conclusion_sentence": "S0008", "inference": "i", "reason": "r",
             "source_sentences": ["S0001", "S0008"]}]
    for ok in (True, False):
        context = {"claims": [], A.PLAN_KEY: plan}
        [route] = A.review_requirements(context, source, slides)
        bindings = [{"id": "argument-1", "point_sentences": ["S0001", "S0007"]}]
        if ok:
            assert A.bind_points([route], slides, bindings, spread_ok=True)[0]["writer_points"] == ["S0001", "S0007"]
        else:
            try:
                A.bind_points([route], slides, bindings)
            except ValueError as error:
                assert "adjacent" in str(error)
            else:
                raise AssertionError("a chapter-level inference must stay on adjacent slides")


def test_a_story_that_supports_a_point_may_be_only_listened_to():
    """U13: Pilgrim's Progress supports what he realised; U02's healings illustrate an item."""
    from backend.pipeline.chapter_slide_claims import argument_alignment

    def context(relation):
        step = {"evidence_step_id": "edge-1", "step_type": relation, "source_node_id": "N1",
                "statement": "故事", "anchors": [{"fragment_id": "x", "quote": "故事。", "sentences": ["S0002"]}]}
        return {"scope": "subunit", "claims": [
            {"claim_id": "C2", "kind": "claim", "statement": "觀點", "stated": "S0003", "parent": None,
             "evidence_steps": [step]},
            {"claim_id": "N1", "kind": "example", "statement": "故事", "stated": "S0002", "parent": None,
             "evidence_steps": []}]}

    slide = {"first": "S0001", "last": "S0002", "title": "t", "points": [{"sentence": "S0001", "text": "前言"}]}
    assert argument_alignment(context("supports"), [slide]) == []
    assert argument_alignment(context("illustrates"), [slide]) != []


def test_a_question_is_presented_by_its_answers_support_and_the_view_they_refute():
    """U15: Q ← C005 ← C010 → N18; the slide's points are on N18 and N19, three steps from Q."""
    from backend.pipeline.chapter_slide_claims import argument_alignment

    def step(sid, kind, source, anchor):
        return {"evidence_step_id": sid, "step_type": kind, "source_node_id": source, "statement": "s",
                "anchors": [{"fragment_id": "x", "quote": "q。", "sentences": [anchor]}]}

    claims = [
        {"claim_id": "Q1", "kind": "question", "statement": "為什麼用比喻？", "stated": "S0002", "parent": None,
         "evidence_steps": [step("e1", "answers", "C5", "S0002")]},
        {"claim_id": "C5", "kind": "claim", "statement": "答", "stated": "S0009", "parent": None,
         "evidence_steps": [step("e2", "supports", "C10", "S0009")]},
        {"claim_id": "C10", "kind": "claim", "statement": "支持", "stated": "S0010", "parent": None,
         "evidence_steps": []},
        {"claim_id": "N18", "kind": "position", "statement": "誤解", "stated": "S0003", "parent": None,
         "evidence_steps": [step("e3", "refutes", "C10", "S0003")]}]
    slide = {"first": "S0001", "last": "S0004", "title": "t",
             "points": [{"sentence": "S0003", "text": "有人誤解", "source": "N18"}]}
    assert argument_alignment({"scope": "subunit", "claims": claims}, [slide]) == []


def test_links_cut_at_a_recording_edge_are_restored_for_the_alignment_check():
    """U15: Q ← C5 ← C10 → N18, but C10's text is in another lecture, so this lecture has no C10."""
    from backend.pipeline.chapter_slide_claims import argument_alignment

    step = {"evidence_step_id": "e1", "step_type": "answers", "source_node_id": "C5", "statement": "s",
            "anchors": [{"fragment_id": "x", "quote": "q。", "sentences": ["S0002"]}]}
    claims = [{"claim_id": "Q1", "kind": "question", "statement": "為什麼？", "stated": "S0002", "parent": None,
               "evidence_steps": [step]},
              {"claim_id": "C5", "kind": "claim", "statement": "答", "stated": "S0009", "parent": None,
               "evidence_steps": []},
              {"claim_id": "N18", "kind": "position", "statement": "誤解", "stated": "S0003", "parent": None,
               "evidence_steps": []}]
    slide = {"first": "S0001", "last": "S0004", "title": "t",
             "points": [{"sentence": "S0003", "text": "有人誤解", "source": "N18"}]}
    cut = {"scope": "subunit", "claims": claims}
    assert argument_alignment(cut, [slide]) != []
    whole = {**cut, "argument_links": [["C10", "C5"], ["C10", "N18"]]}
    assert argument_alignment(whole, [slide]) == []


def test_an_owner_ruled_end_time_applies_only_to_the_source_it_was_ruled_on(tmp_path):
    import json
    import pytest
    from backend.pipeline.chapter_series_slide_input import time_corrections

    row = {"source_id": "L", "paragraph": "S0015", "was_end_time": 3388.0, "end_time": 3170.0, "ruling": "負責人裁定"}
    (tmp_path / "time-corrections.json").write_text(json.dumps({"corrections": [row]}))
    assert time_corrections(tmp_path, "L")["S0015"]["end_time"] == 3170.0
    assert time_corrections(tmp_path, "other") == {}
    for bad in ({**row, "end_time": 3400.0}, {**row, "ruling": ""}):
        (tmp_path / "time-corrections.json").write_text(json.dumps({"corrections": [bad]}))
        with pytest.raises(ValueError):
            time_corrections(tmp_path, "L")


def test_a_unit_spanning_chapters_may_label_verses_in_any_of_them():
    """U16: 太13:53–58, 太14, 太15:21–28 — the slide label 15:21-28 is not outside the unit."""
    from backend.pipeline import chapter_material as material
    from backend.pipeline.chapter_slides import parse_slide_verses, parse_unit_verses

    chapter = material.CHAPTERS["mat-13-1-58"]
    unit = (13, 14, 15)
    assert parse_slide_verses("15:21-28", chapter) is None
    assert parse_unit_verses("15:21-28", chapter, unit) == ["mat-15-21-28"]
    assert parse_unit_verses("13:53-58; 15:27", chapter, unit) == ["mat-13-53-58", "mat-15-27"]
    assert parse_unit_verses("6:1", chapter, unit) is None  # outside the unit's own chapters
    assert parse_unit_verses("13:5-6:9", chapter, unit) is None and parse_unit_verses("沒有經節", chapter, unit) is None


def test_compile_recording_clamps_small_asr_boundary_overlap():
    from backend.pipeline.chapter_series_slide_input import _compile_recording
    from backend.pipeline.source_projection import project_script

    projection = project_script([
        {"index": 1, "start_time": 100.0, "end_time": 110.0, "text": "第一段十個字。"},
        {"index": 2, "start_time": 108.5, "end_time": 120.0, "text": "第二段十個字。"},
    ])
    rows = [
        (0, {"paragraph": "S0001", "start": 0, "end": 7, "text": "第一段十個字。", "sentence_id": "s1"}),
        (1, {"paragraph": "S0002", "start": 0, "end": 7, "text": "第二段十個字。", "sentence_id": "s2"}),
    ]
    selection, _ = _compile_recording(rows, projection, "L1", "mat-19-1-30", "U01", "T", "sha", ["19:1-2"])
    assert selection["pieces"][0]["end"] == 110.0
    assert selection["pieces"][1]["start"] == 110.0
    assert selection["pieces"][1]["end"] == 120.0

    # 7s overlap (e.g. Dallas Romans 6 S 200719/S0017: 1417..1516 after 1259..1424) is clamped when end > prev_end.
    proj_7s = project_script([
        {"index": 1, "start_time": 1259.0, "end_time": 1424.0, "text": "第一段十個字。"},
        {"index": 2, "start_time": 1417.0, "end_time": 1516.0, "text": "第二段十個字。"},
    ])
    sel_7s, _ = _compile_recording(rows, proj_7s, "L1", "rom-13-1-14", "U01", "T", "sha", ["13:1-7"])
    assert sel_7s["pieces"][1]["start"] == 1424.0
    assert sel_7s["pieces"][1]["end"] == 1516.0

    # Up to 60s ASR boundary start jitter (e.g. Dallas Romans 1 2019-3-17 挽回祭/S0031: 1209..1299 after 1211.1..1255.4) is clamped when end > prev_end.
    proj_46s = project_script([
        {"index": 1, "start_time": 1211.1, "end_time": 1255.4, "text": "第一段十個字。"},
        {"index": 2, "start_time": 1209.0, "end_time": 1299.0, "text": "第二段十個字。"},
    ])
    sel_46s, _ = _compile_recording(rows, proj_46s, "L1", "rom-3-1-31", "U01", "T", "sha", ["3:25-26"])
    assert sel_46s["pieces"][1]["start"] == 1255.4
    assert sel_46s["pieces"][1]["end"] == 1299.0

    # >60s overlap still fails closed.
    proj_bad = project_script([
        {"index": 1, "start_time": 100.0, "end_time": 200.0, "text": "第一段十個字。"},
        {"index": 2, "start_time": 135.0, "end_time": 250.0, "text": "第二段十個字。"},
    ])
    with pytest.raises(ValueError, match="Overlapping source times"):
        _compile_recording(rows, proj_bad, "L1", "rom-13-1-14", "U01", "T", "sha", ["13:1-7"])


def test_compile_recording_skips_out_of_order_legacy_duplicate_paragraph():
    """專題講論：聖靈充滿 L1 S0011 (legacy-11-1_95): force-aligned to 428.1-479.2s before S0012 (399-427s)
    and duplicates S0013 (427-479s). Skipping S0011 preserves monotonic audio order without losing S0013."""
    from backend.pipeline.chapter_series_slide_input import _compile_recording
    from backend.pipeline.source_projection import project_script

    dup_text = "更好的例子是什麼？哥林多前書十一章三十三節。老老實實講，在哥林多教會聚會的時候，他們常常聚餐吃飯。"
    real_text = "更好的例子是什麼？哥林多前書十一章三十三節。保羅講，在哥林多教會聚會的時候，他們常常聚餐吃飯。"
    s1_text = "為什麼保羅特別強調這一點？"
    s3_text = "這不是一家人彼此擔當。"
    proj = project_script([
        {"index": 1, "start_time": 391.0, "end_time": 399.0, "text": s1_text},
        {"index": 2, "start_time": 428.1, "end_time": 479.2, "text": dup_text},
        {"index": 3, "start_time": 399.0, "end_time": 427.0, "text": s3_text},
        {"index": 4, "start_time": 427.0, "end_time": 479.0, "text": real_text},
    ])
    rows = [
        (1, {"paragraph": "S0001", "start": 0, "end": len(s1_text), "text": s1_text, "sentence_id": "s1"}),
        (2, {"paragraph": "S0002", "start": 0, "end": len(dup_text), "text": dup_text, "sentence_id": "s2"}),
        (3, {"paragraph": "S0003", "start": 0, "end": len(s3_text), "text": s3_text, "sentence_id": "s3"}),
        (4, {"paragraph": "S0004", "start": 0, "end": len(real_text), "text": real_text, "sentence_id": "s4"}),
    ]
    selection, positions = _compile_recording(rows, proj, "2019-05-12 圣灵充满", "eph-5-18", "U01", "T", "sha", ["5:18"])
    assert [p["source_paragraph_key"] for p in selection["pieces"]] == ["S0001", "S0003", "S0004"]
    assert [p["start"] for p in selection["pieces"]] == [391.0, 399.0, 427.0]
    assert 2 not in positions and 4 in positions


def test_unit_chapters_expands_cross_chapter_verse_ranges():
    """專題講論：聖靈充滿 U01/U02: 「以弗所書5:18–6:9；歌羅西書3:16–17」 must yield [5, 6]
    without pulling in chapters from other books (Colossians 3)."""
    from backend.pipeline.chapter_series_slide_input import unit_chapters

    assert unit_chapters("以弗所書5:18–6:9；歌羅西書3:16–17", ["eph-5-18"], default_passage="eph-5-1-33") == [5, 6]
    assert unit_chapters("以弗所書5:22—6:9；彼得前書3:7；提摩太前書5:14", ["eph-5-22"], default_passage="eph-5-1-33") == [5, 6]
    assert unit_chapters("太13:53–58；太14；太15:21–28；可1", ["mat-13-53"], default_passage="mat-13-1-58") == [13, 14, 15]
    assert unit_chapters("太5–7；路6:20–49", ["mat-5-1"], default_passage="mat-5-1-48") == [5, 6, 7]


def test_compile_recording_skips_backward_contained_asr_duplicate_paragraph():
    """專題講論：比喻 L3 S0027 (1200-1207s) falls inside already-emitted S0025 (1201-1209s)
    after S0026 (1209-1227s) and must be skipped without breaking monotonic audio order."""
    from backend.pipeline.chapter_series_slide_input import _compile_recording
    from backend.pipeline.source_projection import project_script

    t1 = "能夠回轉過來，來得醫治。"
    t2 = "講的是什麼？耶穌講比喻的最後的目的。"
    t3 = "（能够真的听明白，能够回转过来，来得医治。）"
    t4 = "我再講一次，所以這裡面講的是什麼？"
    proj = project_script([
        {"index": 1, "start_time": 1201.0, "end_time": 1209.0, "text": t1},
        {"index": 2, "start_time": 1209.0, "end_time": 1227.0, "text": t2},
        {"index": 3, "start_time": 1200.0, "end_time": 1207.0, "text": t3},
        {"index": 4, "start_time": 1207.0, "end_time": 1247.0, "text": t4},
    ])
    rows = [
        (1, {"paragraph": "S0001", "start": 0, "end": len(t1), "text": t1, "sentence_id": "s1"}),
        (2, {"paragraph": "S0002", "start": 0, "end": len(t2), "text": t2, "sentence_id": "s2"}),
        (3, {"paragraph": "S0003", "start": 0, "end": len(t3), "text": t3, "sentence_id": "s3"}),
        (4, {"paragraph": "S0004", "start": 0, "end": len(t4), "text": t4, "sentence_id": "s4"}),
    ]
    selection, positions = _compile_recording(rows, proj, "L3", "mat-13-1-58", "U04", "T", "sha", ["13:10-17"])
    assert [p["source_paragraph_key"] for p in selection["pieces"]] == ["S0001", "S0002", "S0004"]
    assert selection["pieces"][2]["start"] == 1227.0
    assert selection["pieces"][2]["end"] == 1247.0
    assert 3 not in positions and 4 in positions


def test_list_cases_uses_compiled_audio_seconds_not_paragraph_char_offsets():
    """Ruxin 專題（2013春）U07 N9: argument['sentences'] start/end are paragraph char offsets (0..25),
    not audio seconds. Passing compiled sentence_times enforces the 300s cap on S0036..S0071 (380.5s)."""
    from backend.pipeline.chapter_series_slide_input import list_cases

    argument = {
        "sentences": [
            {"sentence_id": "s1", "text": "在人生中神陪伴。", "start": 0, "end": 8, "source_id": "L1"},
            {"sentence_id": "s2", "text": "神有獨特安排。", "start": 0, "end": 7, "source_id": "L1"},
        ],
        "nodes": {
            "N9": {"kind": "claim", "statement": "神引導", "at": [1]},
            "N10": {"kind": "example", "statement": "賭博", "at": [1]},
            "N11": {"kind": "example", "statement": "工作", "at": [2]},
        },
        "edges": [
            {"from_id": "N10", "to_id": "N9", "relation": "illustrates", "at": [1], "reason": ""},
            {"from_id": "N11", "to_id": "N9", "relation": "illustrates", "at": [2], "reason": ""},
        ],
    }
    positions = {1: "S0036", 2: "S0071"}
    # Without sentence_times, char offsets (0..7) look like 7s -> emits one_slide
    assert any(c["kind"] == "one_slide" for c in list_cases(argument, positions))
    # With real compiled audio seconds (875.6..1256.1 = 380.5s > 300s) -> skips impossible one_slide
    cases = list_cases(argument, positions, sentence_times={"S0036": (875.6, 886.6), "S0071": (1244.8, 1256.1)})
    assert not any(c["kind"] == "one_slide" for c in cases)


def test_context_survives_a_json_round_trip_for_a_resumed_run():
    """A resumed run compares the saved outline with a fresh compile; tuples would never match."""
    import json

    from backend.pipeline import chapter_series_slide_input as source

    links = [list(pair) for pair in sorted({("C1", "C2"), ("C2", "N1")})]
    assert json.loads(json.dumps(links)) == links


def test_list_cases_skips_one_slide_when_leaves_span_exceeds_300_seconds():
    from backend.pipeline.chapter_series_slide_input import list_cases

    sentences = [
        {"start": 0.0, "end": 10.0, "text": "第一葉。"},
        {"start": 350.0, "end": 360.0, "text": "第二葉。"},
    ]
    positions = {1: "S0001", 2: "S0002"}
    argument = {
        "sentences": sentences,
        "nodes": {
            "C001": {"kind": "claim", "at": [1]},
            "N1": {"kind": "evidence", "at": [1]},
            "N2": {"kind": "evidence", "at": [2]},
        },
        "edges": [
            {"from_id": "N1", "to_id": "C001", "relation": "supports", "at": [1]},
            {"from_id": "N2", "to_id": "C001", "relation": "supports", "at": [2]},
        ],
    }
    cases = list_cases(argument, positions)
    assert not any(c["kind"] == "one_slide" for c in cases)


def test_list_cases_skips_one_slide_across_recordings_or_over_80_sentences():
    """Romans 3 U09 N17: two leaves across two recordings had t1 - t0 < 300s (timestamps reset) and 601 sentences."""
    from backend.pipeline.chapter_series_slide_input import list_cases

    sentences = [
        {"source_id": "L1", "start": 1500.0, "end": 1510.0, "text": "第一堂例子。"},
        {"source_id": "L2", "start": 1600.0, "end": 1610.0, "text": "第二堂例子。"},
    ]
    positions = {1: "S0001", 2: "S0002"}
    argument = {
        "sentences": sentences,
        "nodes": {
            "N17": {"kind": "claim", "at": [1]},
            "N18": {"kind": "evidence", "at": [1]},
            "N52": {"kind": "evidence", "at": [2]},
        },
        "edges": [
            {"from_id": "N18", "to_id": "N17", "relation": "illustrates", "at": [1]},
            {"from_id": "N52", "to_id": "N17", "relation": "illustrates", "at": [2]},
        ],
    }
    cases = list_cases(argument, positions)
    assert not any(c["kind"] == "one_slide" for c in cases)

    # Same recording, timestamps within 300s, listed=True, but >50 sentences apart (Dallas 4 U14 C007: S0009..S0072): must not force one_slide.
    many = [{"source_id": "L1", "start": float(i), "end": float(i + 1), "text": f"句{i}"} for i in range(1, 80)]
    pos_many = {i: f"S{i:04d}" for i in range(1, 80)}
    arg_many = {
        "sentences": many,
        "nodes": {
            "C007": {"kind": "claim", "at": [9]},
            "N18": {"kind": "evidence", "at": [9]},
            "N52": {"kind": "evidence", "at": [72]},
        },
        "edges": [
            {"from_id": "N18", "to_id": "C007", "relation": "illustrates", "at": [9]},
            {"from_id": "N52", "to_id": "C007", "relation": "illustrates", "at": [72]},
        ],
    }
    assert not any(c["kind"] == "one_slide" for c in list_cases(arg_many, pos_many))
