import json
import os
from pathlib import Path

import pytest

from backend.pipeline import chapter_slide_eval as ev

KEPT = [{"id": "U1", "start": 0.0, "end": 60.0,
         "text": "我們看五章三節。虛心的人有福了，因為天國是他們的。那個是字原文是現在式。"}]


def bible(tmp_path):
    root = tmp_path / "cuv" / "MAT"
    root.mkdir(parents=True, exist_ok=True)
    (root / "5.json").write_text(json.dumps({"3": "虛心的人有福了！因為天國是他們的。", "4": "哀慟的人有福了！因為他們必得安慰。"},
                                            ensure_ascii=False))
    return ev.Bible(tmp_path / "cuv")


def one_slide(scriptures, notes=(), points=("一", "二")):
    return [{"first": "S0001", "last": "S0003", "title": "八福", "scriptures": list(scriptures),
             "inline_notes": list(notes), "points": [{"sentence": "S0001", "text": t} for t in points]}]


def test_a_verse_he_reads_must_be_on_screen_when_he_reads_it(tmp_path):
    missing = ev.evaluate(one_slide([]), KEPT, candidates=["mat-5-1-200"], bible=bible(tmp_path))["problems"]
    assert any("他在念 mat-5-3" in p for p in missing)
    shown = ev.evaluate(one_slide([{"sentence": "S0001", "slug": "mat-5-3-4"}],
                                  notes=[{"original": "ἐστιν", "explanation": "現在式"}]),
                        KEPT, candidates=["mat-5-1-200"], bible=bible(tmp_path))["problems"]
    assert shown == []


def test_original_language_he_explains_must_be_on_the_slide(tmp_path):
    problems = ev.evaluate(one_slide([{"sentence": "S0001", "slug": "mat-5-3"}]), KEPT,
                           candidates=["mat-5-1-200"], bible=bible(tmp_path))["problems"]
    assert problems == ["八福（S0003）: 他在講原文或文法，這一張沒有原文註解或相應要點"]
    noted = one_slide([{"sentence": "S0001", "slug": "mat-5-3"}], points=("一", "「是」是現在式"))
    assert ev.evaluate(noted, KEPT, candidates=["mat-5-1-200"], bible=bible(tmp_path))["problems"] == []


def test_reading_exemption_requires_the_verse_to_be_displayed_already(tmp_path):
    from backend.pipeline.chapter_slide_eval import Bible,displayed_reading_sentences
    book=tmp_path/'MAT';book.mkdir()
    text='虛心的人有福了因為天國是他們的'
    (book/'5.json').write_text(json.dumps({'3':text}))
    lines=[{'id':'S0001','text':text},{'id':'S0002','text':text},
           {'id':'S0003','text':'這一節的解釋需要特別留意上下文和神學觀念，不能讀進自己的意思。'}]
    slides=[{'first':'S0001','scriptures':[{'sentence':'S0002','slug':'mat-5-3'}]}]
    assert displayed_reading_sentences(slides,lines,bible=Bible(tmp_path))=={'S0002'}


def test_story_phrase_is_not_a_scripture_reading(tmp_path):
    book = tmp_path / "JOS"
    book.mkdir()
    verse = "那些人就往約但河的渡口追趕他們去了。追趕他們的人一出去，城門就關了。"
    (book / "2.json").write_text(json.dumps({"7": verse}, ensure_ascii=False))
    bible = ev.Bible(tmp_path)
    passage = ["jos-2-7"]
    kept = [{"id": "U1", "start": 0, "end": 40, "text": "可是他們出去，城門就關了。"}]
    assert ev.evaluate(one_slide([]), kept, candidates=passage, bible=bible)["problems"] == []
    kept[0]["text"] = verse
    assert ev.evaluate(one_slide([]), kept, candidates=passage, bible=bible)["problems"]


def test_slide_eval_checks_the_required_diagram_in_its_retained_claim_scope(tmp_path):
    lecture = "2011 NYSC 專題：馬太福音釋經（二）1"
    figure = {"sha256": "d" * 64, "title": "結構", "layout": "overview",
              "kind": "professor", "origin": "原圖", "svg": "<svg/>", "labels": ["結構"]}
    context = {"lecture": lecture, "diagram_contract": "claim-bound.v1", "claims": [
        {"claim_id": "G01-CL0001", "stated": "S0002", "diagrams": [figure]},
    ]}
    slides = one_slide([], points=("原文是現在式", "二"))
    library = bible(tmp_path)
    assert any("論證圖缺漏" in p for p in ev.evaluate(
        slides, KEPT, candidates=[], bible=library, context=context)["problems"])
    slides[0]["diagram_ref"] = figure["sha256"]
    assert ev.evaluate(slides, KEPT, candidates=[], bible=library, context=context)["problems"] == []
    context["claims"][0]["stated"] = "S0100"
    assert any("沒有連到本張" in p for p in ev.evaluate(
        slides, KEPT, candidates=[], bible=library, context=context)["problems"])
    slides[0].pop("diagram_ref")
    assert ev.evaluate(slides, KEPT, candidates=[], bible=library, context=context)["problems"] == []


def test_a_complete_summary_can_appear_when_the_matching_question_begins():
    from backend.pipeline.chapter_slide_point_timing import evaluate_points

    source = [{"id": sid, "text": text, "start": start} for sid, text, start in [
        ("S0001", "現在講下一段。", 0),
        ("S0002", "七章十二節跟前一段有沒有因果關係？", 5),
        ("S0003", "七至十一節談向神禱告，十二節談怎樣待人。", 16),
        ("S0004", "所以兩段沒有因果關係。", 28)]]
    text = "兩段分別談向神禱告與怎樣待人，因此沒有因果關係"
    packet = {"slides": [{"first": "S0001", "last": "S0004", "points": [
        {"sentence": "S0002", "text": text}]}], "source": source}

    def ask(state, questions):
        assert "答案完整且屬於這個問題" in questions["0:whole:S0002"]["instructions"]
        assert set(questions) == {f"0:whole:{line['id']}" for line in source}
        return {key: "none" if key.endswith("S0001") else "full" for key in questions}

    row, = evaluate_points(packet, ask, model="jev-test", max_bytes=128000)
    assert (row["status"], row["expected_sentence"]) == ("correct", "S0002")
    packet["slides"][0]["points"][0]["sentence"] = "S0001"
    row, = evaluate_points(packet, ask, model="jev-test", max_bytes=128000)
    assert (row["status"], row["expected_sentence"]) == ("early", "S0002")


def test_all_points_are_checked_per_slide():
    from backend.pipeline.chapter_slide_point_timing import evaluate_points

    packet = {
        "source": [{"id": f"S000{i}", "text": f"原文{i}。", "start": i * 10} for i in range(1, 6)],
        "slides": [
            {"first": "S0001", "last": "S0003", "points": [
                {"sentence": "S0001", "text": "這句是答案。"},
                {"sentence": "S0003", "text": "這句是問題嗎？"},
            ]},
            {"first": "S0004", "last": "S0005", "points": [
                {"sentence": "S0004", "text": "當時已經講出這個意思。"},
                {"sentence": "S0005", "text": "原文沒有提到的結論。"},
            ]},
        ],
    }
    seen = []

    def ask(state, questions):
        ids = set(state["原文"])
        seen.append(ids)
        assert {key.rsplit(":", 1)[1] for key in questions} == ids
        if "S0001" in ids:
            assert "答案完整且屬於這個問題" in questions["0:whole:S0001"]["instructions"]
            assert "是否已開始談這個具體問題" in questions["1:whole:S0001"]["instructions"]
            full = {"0:whole:S0002", "1:whole:S0001", "1:whole:S0003"}
        else:
            full = {"0:whole:S0004"}
        return {key: "full" if key in full else "other" for key in questions}

    rows = evaluate_points(packet, ask, model="jev", max_bytes=128000)
    assert seen == [{"S0001", "S0002", "S0003"}, {"S0004", "S0005"}]
    assert [(item["status"], item.get("expected_sentence"), item.get("delta_seconds")) for item in rows] == [
        ("early", "S0002", -10), ("correct", "S0003", 0), ("correct", "S0004", 0), ("unresolved", None, None),
    ]


def test_verbatim_point_keeps_its_valid_anchor_even_with_an_earlier_paraphrase():
    from backend.pipeline.chapter_slide_point_timing import evaluate_points

    source = [
        {"id": "S0001", "text": "你們的任務便是發光。", "start": 0},
        {"id": "S0002", "text": "門徒的使命就是要發光。", "start": 10},
    ]
    packet = {"source": source, "slides": [{
        "first": "S0001", "last": "S0002", "points": [
            {"sentence": "S0002", "text": "門徒的使命就是要發光"},
        ],
    }]}

    def no_call(*_):
        raise AssertionError("a verbatim point at its anchor should make no call")

    row, = evaluate_points(packet, no_call, model="jev", max_bytes=128000)
    assert (row["status"], row["expected_sentence"]) == ("correct", "S0002")


def test_question_timing_can_use_the_start_of_a_multisentence_question():
    from backend.pipeline.chapter_slide_point_timing import evaluate_points

    source = [{"id": f"S{i:04d}", "start": i * 3, "text": text} for i, text in enumerate([
        "問：我想問一下，這個問題可能是從聖經字面上的意思。",
        "似乎休妻再娶就是犯了淫亂。",
        "反而多妻，只是說不可以作長老。",
    ], 1)]
    packet = {"source": source, "slides": [{"first": "S0001", "last": "S0003", "points": [
        {"sentence": "S0001", "text": "問：休妻再娶犯淫亂，多妻卻只禁作長老？"}]}]}

    def ask(state, questions):
        assert "同一輪發言" in questions["0:whole:S0001"]["instructions"]
        assert set(state["原文"]) == {"S0001", "S0002", "S0003"}
        return {key: "full" for key in questions}

    row, = evaluate_points(packet, ask, model="jev", max_bytes=128000)
    assert (row["status"], row["expected_sentence"]) == ("correct", "S0001")


POINT_TIMING_CASES = json.loads(
    (Path(__file__).parent / "fixtures/chapter_slides/subunit_point_timing_regressions.json").read_text()
)


def check_point_timing_case(case, ask, model):
    from backend.pipeline.chapter_slide_point_timing import evaluate_points, timing_adjustments
    from backend.pipeline.claim_flash_common import JEV_BYTES

    packet = case["packet"]
    rows = evaluate_points(packet, ask, model=model, max_bytes=JEV_BYTES)
    assert [row["expected_sentence"] for row in rows] == case["expected_anchors"]
    assert all(row["status"] == "correct" for row in rows)
    assert timing_adjustments(packet["slides"], packet["source"], rows) == []


@pytest.mark.parametrize("case", POINT_TIMING_CASES, ids=lambda case: case["id"])
def test_subunit_point_timing_golden_replays_the_recorded_jev_answer(case):
    from backend.pipeline.evidence_refresh import MODEL, digest

    saved = case["recorded_jev"]
    assert saved["model"] == MODEL, "Run the timing golden cases with the new Jev model"

    def ask(state, questions):
        request = {"model": MODEL, "state": state, "questions": questions}
        assert digest(request) == saved["request_sha256"], "Run fresh Jev golden Eval after a timing prompt change"
        assert set(questions) == set(saved["answers"])
        return saved["answers"]

    check_point_timing_case(case, ask, MODEL)


@pytest.mark.parametrize("case", POINT_TIMING_CASES, ids=lambda case: case["id"])
def test_subunit_point_timing_golden_with_jev(case):
    from dotenv import load_dotenv

    from backend.pipeline.claim_flash_common import jev
    from backend.pipeline.evidence_refresh import MODEL, JevPort

    artifacts = os.environ.get("WANG_SLIDE_POINT_TIMING_ARTIFACTS")
    if not artifacts:
        pytest.skip("Set WANG_SLIDE_POINT_TIMING_ARTIFACTS to run or replay Jev")
    load_dotenv()
    check_point_timing_case(case, lambda state, questions: jev(Path(artifacts), JevPort(), state, questions), MODEL)


def test_matthew_conclusion_timing_keeps_reference_and_statement_distinctions():
    from backend.pipeline.chapter_slide_point_timing import evaluate_points

    def check(text, original, at, answers, verify):
        source = [{"id": f"S{i:04d}", "text": line, "start": i * 10}
                  for i, line in enumerate(original, 1)]
        packet = {"source": source, "slides": [{
            "first": source[0]["id"], "last": source[-1]["id"],
            "points": [{"sentence": f"S{at:04d}", "text": text}],
        }]}

        def ask(_, questions):
            verify(questions)
            return {key: answers[int(key[-4:]) - 1] for key in questions}

        row, = evaluate_points(packet, ask, model="jev", max_bytes=128000)
        return row

    def quote(questions):
        for q in questions.values():
            assert "七章十二節" in q["instructions"] and "律法和先知" in q["instructions"]
            assert "歸給" in q["instructions"]

    def assertion(questions):
        for q in questions.values():
            assert "同張完整原文" in q["instructions"]
            assert "同一個具體問題" in q["instructions"]

    row = check("七章十二節末尾的「律法和先知」", [
        "五章十七節：『莫想我來要廢掉律法和先知。』",
        "七章十二節：『因為這就是律法和先知的道理。』",
    ], 2, ["none", "full"], quote)
    assert (row["status"], row["expected_sentence"]) == ("correct", "S0002")

    row = check("門徒的義要勝過文士和法利賽人的義", [
        "所以門徒的義要什麼？", "五章十七節到四十八節，要勝過文士和法利賽人的義。",
    ], 1, ["full", "full"], assertion)
    assert (row["status"], row["expected_sentence"]) == ("correct", "S0001")

    row = check("接著講禱告的問題", [
        "六章一節到七章十一節，講到施捨。", "然後六章五節到第十一節，講到禱告的問題。",
    ], 2, ["none", "full"], assertion)
    assert (row["status"], row["expected_sentence"]) == ("correct", "S0002")

    row = check("7:13-27 是門徒使命的結論", [
        "七章十三節到二十七節又是另一個結論。",
        "跟這裡有關係，就是跟門徒的使命有關係。",
        "就講到整個門徒的使命的結論。",
    ], 2, ["partial", "partial", "full"], assertion)
    assert (row["status"], row["expected_sentence"]) == ("early", "S0003")


def test_scripture_without_writer_time_locates_first_reading_and_keeps_verified_repeat(tmp_path):
    from backend.pipeline.chapter_slide_scripture_timing import locate_readings

    text = "從前有許多先知和義人要看你們所看的，卻沒有看見；要聽你們所聽的，卻沒有聽見。"
    path = tmp_path / "MAT" / "13.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"17": text}))
    source = [
        {"id": "S0098", "text": "從前有許多先知和義人，要……"},
        {"id": "S0099", "text": "「" + text + "」"},
        {"id": "S0117", "text": "再來回顧這段引文。"},
    ]
    raw = [{"first": "S0098", "title": "讀經", "scriptures": [{"ref": "馬太福音 13:17"}]}]
    verified = [{"sentence": "S0117", "slug": "mat-13-17"}]

    def no_extra_call(*_):
        pytest.fail("The confirmed repeat and clear original reading require no model call")

    placed, problems = locate_readings(raw, source, verified, no_extra_call, bible=ev.Bible(tmp_path))
    assert problems == []
    assert placed == [{"sentence": "S0099", "slug": "mat-13-17"}, *verified]


def test_partial_scripture_reading_uses_jev_and_fails_closed_without_a_position(tmp_path):
    from backend.pipeline.chapter_slide_scripture_timing import locate_readings

    path = tmp_path / "MAT" / "5.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"28": "凡看見婦女就動淫念的，這人心裏已經與她犯姦淫了。"}))
    source = [
        {"id": "S0118", "text": "所以耶穌所說的不是「凡看見婦女就動起淫念」，不是。"},
        {"id": "S0119", "text": "就是說你看婦女，為了、意志決定要跟她採取行動。"},
    ]
    raw = [{"first": "S0118", "title": "引述與譯法", "scriptures": [{"ref": "馬太福音 5:28"}]}]

    def ask(state, questions):
        assert "凡看見婦女" in state["候選經文"]["mat-5-28"]
        assert "直接引述一節的部分也算" in questions["mat-5-28:S0118"]["instructions"]
        return {"mat-5-28:S0118": "start", "mat-5-28:S0119": "other"}

    placed, problems = locate_readings(raw, source, [], ask, bible=ev.Bible(tmp_path))
    assert problems == []
    assert placed == [{"sentence": "S0118", "slug": "mat-5-28"}]
    placed, problems = locate_readings(raw, source, [],
        lambda _, questions: dict.fromkeys(questions, "uncertain"), bible=ev.Bible(tmp_path))
    assert placed == []
    assert problems == ["引述與譯法：無法定位 mat-5-28 的實際朗讀"]
    unplaced = []
    placed, problems = locate_readings(raw, source, [],
        lambda _, questions: dict.fromkeys(questions, "other"), bible=ev.Bible(tmp_path), unplaced=unplaced)
    assert (placed, problems) == ([], [])
    assert unplaced == ["引述與譯法：mat-5-28 沒有定位到朗讀，未顯示"]


def test_parallel_scriptures_follow_their_own_spoken_reference(tmp_path):
    from backend.pipeline.chapter_slide_scripture_timing import locate_readings

    shared = "要看你們所看的，卻沒有看見；要聽你們所聽的，卻沒有聽見。"
    for book, chapter, verse, people in (("MAT", 13, 17, "義人"), ("LUK", 10, 24, "君王")):
        path = tmp_path / book / f"{chapter}.json"
        path.parent.mkdir()
        path.write_text(json.dumps({str(verse): "從前有許多先知和" + people + shared}))
    raw = [{"first": "S0099", "title": "平行經文",
            "scriptures": [{"ref": "馬太福音 13:17"}, {"ref": "路加福音 10:24"}]}]
    source = [
        {"id": "S0099", "text": "「從前有許多先知和義人" + shared + "」"},
        {"id": "S0103", "text": "就是那個字。"},
        {"id": "S0105", "text": "路加啊，第十章二十四節：「從前有許多先知和君王" + shared + "」"},
    ]
    placed, errors = locate_readings(raw, source, [],
        lambda *_: pytest.fail("Distinct readings and explicit references are sufficient"),
        bible=ev.Bible(tmp_path))
    assert errors == []
    assert placed == [{"sentence": "S0099", "slug": "mat-13-17"},
                      {"sentence": "S0105", "slug": "luk-10-24"}]


def test_owner_display_anchor_is_independent_of_the_writers_evidence_sentence(monkeypatch):
    from backend.pipeline import chapter_slide_cases, chapter_slide_point_timing as timing

    source = [
        {"id": "S0063", "start": 0, "text": "溫柔就是虛心，願意領教。"},
        {"id": "S0064", "start": 8, "text": "溫柔包括這個觀念在這裡。"},
    ]
    slides = [{"first": "S0063", "last": "S0064", "title": "虛心受教",
               "points": [{"sentence": "S0063", "text": "溫柔包括虛心領教"}]}]
    record = {"lecture": "Lecture", "slides": slides, "point_anchor_basis": "evidence"}
    monkeypatch.setattr(chapter_slide_cases, "cases_for", lambda _, **__: [{
        "kind": "point", "source_text": source[1]["text"], "pattern": "虛心領教", "why": "已確認的播放位置"}])
    locks = timing.owner_locks(record, source)
    points = timing.evaluate_points(record | {"source": source},
        lambda *_: pytest.fail("A confirmed owner position requires no Jev call"), model="jev", max_bytes=128000,
        locks=locks)
    plan = timing.make_plan(record, source, points, "jev")
    assert slides[0]["points"][0]["sentence"] == "S0063"
    assert timing.apply_adjustments(slides, source, plan["adjustments"])[0]["points"][0]["sentence"] == "S0064"


def test_a_language_name_alone_is_background_not_an_original_note():
    """U11: 「只懂希臘文的人不會這樣講」 argues from the Aramaic setting; it explains no word."""
    from backend.pipeline.chapter_slide_eval import _EXPLAINS_ORIGINAL as explains

    for text in ("只有講亞蘭文的人才會這麼講，不懂亞蘭文、只懂希臘文的人，不會講這句話。",
                 "講希臘文的人要講什麼？"):
        assert not explains.search(text)
    for text in ("這個字在希臘文的意思是赦免。", "希臘文的動詞是現在式。", "這是不定過去式"):
        assert explains.search(text)


def test_a_long_unit_is_reviewed_in_windows_and_a_short_one_is_not():
    """U15 lecture 2 (about 25 slides) was reviewed in one call and the findings changed every run."""
    from backend.pipeline.chapter_slide_eval import WINDOW_SLIDES, review_windows

    def packet(count, routes=()):
        slides = [{"first": f"S{i * 10 + 1:04d}", "last": f"S{i * 10 + 10:04d}", "title": f"t{i}", "points": []}
                  for i in range(count)]
        return {"criteria": {"faithfulness": "f"}, "slides": slides,
                "source": [{"id": f"S{n:04d}", "text": "x"} for n in range(1, count * 10 + 1)],
                "argument_requirements": list(routes), "claims": []}

    assert review_windows(packet(WINDOW_SLIDES)) == []
    route = {"id": "argument-1", "conclusion_slide": "S0171", "source_slides": {"S0005": "S0001", "S0175": "S0171"},
             "source_sentences": ["S0005", "S0175"]}
    windows = review_windows(packet(20, [route]))
    assert [len(w["slides"]) for w in windows] == [8, 8, 4]
    assert [w["slides"][0]["first"] for w in windows] == ["S0001", "S0081", "S0161"]
    last = windows[2]
    assert [r["id"] for r in last["argument_requirements"]] == ["argument-1"]
    assert "argument_requirements" not in windows[0]
    # The slide the inference cites, and the neighbour, are shown for reference only.
    assert "S0001" in {s["first"] for s in last["context_slides"]}
    assert "S0151" in {s["first"] for s in last["context_slides"]}
    assert {line["id"] for line in last["source"]} >= {"S0005", "S0175", "S0161"}
    assert all(s["first"] not in {w["first"] for w in last["slides"]} for s in last["context_slides"])


def test_a_bare_verse_number_is_read_in_the_chapter_the_slide_cites():
    """U15: 「二十三節」 alone was placed as Mark 4:9, which differs from 4:23 only by 「耶穌又說」."""
    from backend.pipeline.chapter_slide_scripture_timing import bare_verse_slugs

    known = {"mrk-4-22-24", "mrk-4-9", "mrk-4-23", "mrk-4-10"}
    assert bare_verse_slugs("二十三節，耶穌講完比喻之後又說：「有耳可聽的，就應當聽！」", known) == {"mrk-4-23"}
    assert bare_verse_slugs("所以耶穌是要你聽懂他的比喻呢", known) == set()
    # Two chapters cited on one slide: a bare number is ambiguous, so it is not guessed.
    assert bare_verse_slugs("二十三節", {"mrk-4-9", "mat-13-3"}) == set()


def test_a_point_a_few_seconds_early_is_a_reminder_but_a_long_early_one_still_fails():
    """U15 lecture 2: a point 14 s early stopped the unit; 39 s early still should."""
    from backend.pipeline.chapter_slide_eval import _assemble_checks

    slides = [{"first": "S0001", "points": [{"sentence": "S0001"}, {"sentence": "S0002"}]}]

    def timing(delta):
        return {"points": [
            {"slide": "S0001", "point": 0, "sentence": "S0001", "status": "correct", "evidence": "ok"},
            {"slide": "S0001", "point": 1, "sentence": "S0002", "status": "early", "delta_seconds": delta,
             "evidence": "S0002 出現太早"}]}

    [row] = [r for r in _assemble_checks(slides, [], timing(-14.46)) if r["criterion"] == "timing"]
    assert row["passed"] is True and "提醒" in row["evidence"]
    [row] = [r for r in _assemble_checks(slides, [], timing(-38.93)) if r["criterion"] == "timing"]
    assert row["passed"] is False


def test_a_sentence_that_starts_one_verse_is_still_asked_about_the_next_verse_of_the_chapter():
    """U15 lecture 3: Jev was never asked whether S0239, which opens 13:13, also opens 13:15."""
    from backend.pipeline.chapter_slide_scripture_timing import _same_chapter

    assert _same_chapter("mat-13-13", "mat-13-15")
    assert not _same_chapter("mat-13-13", "mat-14-15") and not _same_chapter("mat-13-13", "mrk-13-15")


def test_a_receipt_keeps_validating_after_the_faithfulness_wording_changes():
    """2026-12-02: editing the unit faithfulness wording made published 太5 and 太6 return 409,
    because their receipts did not store the criteria they were judged under."""
    from backend.pipeline import chapter_slide_eval as ev

    packet = {"criteria": dict(ev.SEMANTIC_CRITERIA), "slides": [], "source": []}
    packet["criteria"]["coverage"] = ev.SUBUNIT_COVERAGE
    older = {**packet, "criteria": {**packet["criteria"],
             "faithfulness": ev.SEMANTIC_CRITERIA["faithfulness"] + ev._PUBLISHED_SUBUNIT_FAITHFULNESS_V1}}
    # The wording used before 2026-12-01 is kept, and differs from today's.
    assert older["criteria"]["faithfulness"] != ev.SEMANTIC_CRITERIA["faithfulness"] + ev._PUBLISHED_SUBUNIT_FAITHFULNESS_V1 + "x"
    assert "生活類比" not in ev._PUBLISHED_SUBUNIT_FAITHFULNESS_V1
    assert "口語若省略主語、對象或範圍" in ev._PUBLISHED_SUBUNIT_FAITHFULNESS_V1


def test_a_series_input_is_proved_from_the_published_transcript():
    from backend.pipeline.chapter_listening_units import series_rows_sha256

    rows = [{"text": "第一段。", "start_time": 0.0, "end_time": 10.0},
            {"text": "第二段。", "start_time": 12.0, "end_time": 30.0}]
    plain = series_rows_sha256(rows, ["S0001", "S0002"], {})
    assert plain == series_rows_sha256(rows, ["S0002", "S0001"], {})
    fixed = series_rows_sha256(rows, ["S0002"], {"S0002": {"was_end_time": 30.0, "end_time": 25.0}})
    assert fixed != series_rows_sha256(rows, ["S0002"], {})
    import pytest
    with pytest.raises(ValueError):  # the published transcript changed: the ruling no longer applies
        series_rows_sha256(rows, ["S0002"], {"S0002": {"was_end_time": 99.0, "end_time": 25.0}})
    with pytest.raises(ValueError):
        series_rows_sha256(rows, ["S0009"], {})


def test_review_windows_does_not_bridge_distant_cited_slide_gap():
    """U07 S0532 cited S0025; envelope low..high dragged 500 unrelated sentences into a 1-slide window."""
    from backend.pipeline.chapter_slide_eval import review_windows

    slides = [{"first": f"S{i * 10 + 1:04d}", "last": f"S{i * 10 + 10:04d}", "title": f"t{i}", "points": []}
              for i in range(20)]
    route = {"id": "argument-1", "conclusion_slide": "S0191", "source_slides": {"S0005": "S0001", "S0195": "S0191"},
             "source_sentences": ["S0005", "S0195"]}
    packet = {"criteria": {"faithfulness": "f"}, "slides": slides,
              "source": [{"id": f"S{n:04d}", "text": "x"} for n in range(1, 201)],
              "argument_requirements": [route], "claims": []}
    windows = review_windows(packet)
    last_sids = {line["id"] for line in windows[-1]["source"]}
    assert {"S0005", "S0195", "S0191"} <= last_sids
    assert "S0050" not in last_sids  # gap between cited S0001..S0010 and neighbor S0151..S0200 must not be dragged in


def test_reads_scripture_matches_unquoted_reading_after_spoken_reference_prefix():
    """Romans 3 U04 S0029: spoken chapter/verse intro precedes unquoted multi-clause CUV reading."""
    from backend.pipeline.chapter_slide_eval import Bible, reads_scripture

    bible = Bible()
    assert reads_scripture(
        "第一章19節，羅馬書一章19節，神的事人所能知道的，原顯明在人心裏。",
        "rom-1-19-20",
        bible,
    )
    assert not reads_scripture(
        "第一章啊，第20節，我們從第19節開始唸了。",
        "rom-1-19-20",
        bible,
    )


def test_bare_book_name_disambiguates_parallel_verses_on_same_slide():
    """Romans 4 U07 S0761: 「你看民數記一樣，耶和華不輕易發怒…」 must switch from exo-34-6-7 to num-14-18."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide, bare_book_slugs
    from backend.pipeline.chapter_slide_eval import Bible

    known = {"exo-34-6-7", "num-14-18"}
    assert bare_book_slugs("你看民數記一樣，耶和華不輕易發怒", known) == {"num-14-18"}
    source = {
        "S0732": "耶和華耶和華是有憐憫有恩典的神，不輕易發怒，並有豐盛的慈愛和誠實，為千萬人存留慈愛，赦免罪孽過犯和罪惡。",
        "S0761": "你看民數記一樣，耶和華不輕易發怒，並有豐盛的慈愛，赦免罪孽和過犯，萬不以有罪的為無罪，必追討他們的罪，自父及子直到三四代。",
    }
    placements, problems = _readings_for_slide({"title": "神公義與憐憫"}, source, known, set(), Bible(), ask=None)
    assert not problems
    assert ("S0732", "exo-34-6-7") in placements
    assert ("S0761", "num-14-18") in placements
    assert ("S0761", "exo-34-6-7") not in placements


def test_reads_scripture_matches_core_verse_clause_after_spoken_quote_intro():
    """Romans 7 U08 S0106: speaker slipped chapter/verse number but quoted core clause after 告訴我們說，."""
    from backend.pipeline.chapter_slide_eval import Bible, reads_scripture

    bible = Bible()
    assert reads_scripture("羅馬第二章第六節告訴我們說，我們已經在罪上死了", "rom-6-2", bible)
    assert not reads_scripture("羅馬第二章第六節告訴我們說，今天天氣很好", "rom-6-2", bible)


def test_explicit_chapter_verse_not_widened_by_bare_book_slugs():
    """Romans 11 U08 S0126/S0128/S0139: naming 出埃及記七章22節 must NOT pull in exo-8-19/exo-7-13."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    known = {"exo-7-13", "exo-7-22", "exo-8-19", "exo-10-20", "exo-11-10"}
    source = {
        "S0125": "你看七章13節，法老心裏剛硬，不肯聽從摩西、亞倫，正如耶和華所說的。",
        "S0126": "然後呢出埃及記七章22節，法老心剛硬不聽摩西亞倫，正如耶和華所說的。",
        "S0128": "出埃及記八章19節，法老心剛硬不肯聽摩西、亞倫，正如耶和華所說的。",
        "S0137": "第10章20節，但耶和華使法老心剛硬不容以色列人去。",
        "S0139": "出埃及記11章第10節，耶和華使法老心剛硬不容許以色列人",
    }
    placements, problems = _readings_for_slide({"title": "法老心硬的先後"}, source, known, set(), Bible(), ask=None)
    assert not problems
    assert ("S0126", "exo-7-22") in placements
    assert ("S0126", "exo-8-19") not in placements
    assert ("S0128", "exo-8-19") in placements
    assert ("S0128", "exo-7-13") not in placements
    assert ("S0128", "exo-7-22") not in placements
    assert ("S0139", "exo-11-10") in placements
    assert ("S0139", "exo-10-20") not in placements


def test_grammar_words_and_editorial_greek_glosses_in_fidelity_check():
    """Dallas Romans 6 U08: 文法/語法 in slide point satisfies grammar check, and editorial parenthetical Greek glosses in verse quote do not false-trigger."""
    from backend.pipeline import chapter_slide_eval

    slides = [
        {
            "first": "S0001", "last": "S0001", "title": "不可虧欠並非禁止借貸",
            "points": [{"sentence": "S0001", "text": "不可虧欠人並非禁止貸款經營事業。"}],
            "scriptures": [{"sentence": "S0001", "slug": "rom-13-8"}],
        },
        {
            "first": "S0002", "last": "S0002", "title": "相愛之債與兩種讀法",
            "points": [{"sentence": "S0002", "text": "兩讀法文法皆通，卻不能並存；不能單憑文法，須按脈絡抉擇。"}],
            "scriptures": [],
        },
    ]
    lines = [
        {"id": "U001", "start": 0.0, "end": 10.0, "text": "羅13:8 『凡事都不可虧欠人（Μηδενὶ μηδὲν ὀφείλετε），惟有彼此相愛要常以為虧欠 （εἰ μὴ τὸ ἀλλήλους ἀγαπᾶν）。』"},
        {"id": "U002", "start": 10.0, "end": 20.0, "text": "希臘原文：ὁ γὰρ ἀγαπῶν τὸν ἕτερον νόμον πεπλήρωκεν ，這句話有兩個可能。"},
    ]
    result = chapter_slide_eval.evaluate(slides, lines, candidates=["rom-13-1-14"])
    assert not any("他在講原文或文法" in p for p in result["problems"])


def test_parallel_gospel_reading_does_not_flip_back_to_lower_overlap_active_verse():
    """Ruxin Romans 8 U18 S0154: full reading of Mark 5:22-23 after Matthew 9:18 must match mrk-5-22-23, not stay hijacked by mat-9-18."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    known = {"mat-9-18", "mrk-5-22-23"}
    source = {
        "S0141": "耶穌說這話的時候，有一個管會堂的來拜他說，我女兒剛纔死了，求你去按手在他身上，他就必活了。",
        "S0151": "馬可說什麼？",
        "S0154": "有一個管會堂的名叫睚魯來見耶穌，就俯伏在他腳前，再三的求他說，我的小女兒快要死了，求你去按手在她身上，使她痊癒得以活了。",
    }
    placements, problems = _readings_for_slide({"title": "福音書對照"}, source, known, set(), Bible(), ask=None)
    assert not problems
    assert ("S0141", "mat-9-18") in placements
    assert ("S0154", "mrk-5-22-23") in placements
    assert ("S0154", "mat-9-18") not in placements


def test_piecemeal_clause_by_clause_reading_places_wanted_verse_at_first_clause():
    """Ruxin Romans 8 U18 S0492-S0502: expounding John 5:24 clause by clause with Greek notes places jhn-5-24 at S0492."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0490": "還重要，這還沒有，再講下面講清楚一點怎麼樣？",
        "S0492": "阿門阿門我告訴你們，不是我是阿門阿門，耶穌說阿門是什麼？",
        "S0494": "那繼續聽我話的人，又是現在分詞。",
        "S0498": "所以 ἀκούω 應該翻成聽從。",
        "S0502": "那繼續信纔有來生就有永生，今天就有了。",
    }
    # Simulate Jev returning no single-sentence "start"
    placements, problems = _readings_for_slide(
        {"title": "持續信從與得救"}, source, {"jhn-5-24"}, set(), Bible(), ask=lambda *a, **kw: {}
    )
    assert not problems
    assert ("S0492", "jhn-5-24") in placements


def test_greek_transliteration_in_point_satisfies_original_term_check():
    """Dallas Romans 3 U05 S0028/S0036: writing 'sarx' in a point satisfies the Greek term check for 'σάρξ'."""
    from backend.pipeline import chapter_slide_eval

    slides_ok = [
        {
            "first": "S0001", "last": "S0001", "title": "七章的展開與摘要",
            "points": [{"sentence": "S0001", "text": "七章5–6節先談屬 sarx 的處境。"}],
            "scriptures": [],
        },
    ]
    slides_missing = [
        {
            "first": "S0001", "last": "S0001", "title": "七章的展開與摘要",
            "points": [{"sentence": "S0001", "text": "七章5–6節先談這個處境（unrelated English word）。"}],
            "scriptures": [],
        },
    ]
    lines = [
        {"id": "U001", "start": 0.0, "end": 10.0, "text": "你看七章五節到六節，談到屬「σάρξ, sarx」的情況。"},
    ]
    res_ok = chapter_slide_eval.evaluate(slides_ok, lines, candidates=["rom-7-1-25"])
    assert not any("他在講原文或文法" in p for p in res_ok["problems"])

    res_missing = chapter_slide_eval.evaluate(slides_missing, lines, candidates=["rom-7-1-25"])
    assert any("他在講原文或文法" in p for p in res_missing["problems"])


def test_piecemeal_fallback_anchors_at_explicit_citation_and_skips_earlier_verse():
    """Dallas Romans 3 U09: rom-8-13 cited in compact form '在羅8:12-13命令' at S0051 must not be hijacked by S0008."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0001": "各位看，羅馬書第八章強調：耶穌完成救贖的工作後，聖靈帶來義和生命。",
        "S0008": "因此，保羅在第八章第十節跟十一節必須來說明：『雖然你們的身體因罪而死，聖靈因義帶來生命。』",
        "S0009": "這位聖靈將來要使你們必死的身體又活過來。",
        "S0051": "所以保羅在羅8:12-13命令基督徒靠聖靈治死身體（σώμα, physical body）的惡行。",
    }
    placements, problems = _readings_for_slide(
        {"title": "聖靈賜生命"}, source, {"rom-8-10-11", "rom-8-13"}, set(), Bible(), ask=lambda *a, **kw: {}
    )
    assert not problems
    assert ("S0051", "rom-8-13") in placements
    assert ("S0008", "rom-8-13") not in placements


def test_grammar_words_includes_shishi_tense_term():
    """Dallas Romans 3 U14 S0125: 過去時式 satisfies the original-term/grammar check."""
    from backend.pipeline import chapter_slide_eval

    slides = [{
        "first": "S0001", "last": "S0001", "title": "過去時式與過去經驗",
        "points": [{"sentence": "S0001", "text": "七章五至十三節使用過去時式，代表過去經驗。"}],
        "scriptures": [],
    }]
    lines = [{"id": "U001", "start": 0.0, "end": 10.0, "text": "這裡原文的動詞是用過去時態。"}]
    res = chapter_slide_eval.evaluate(slides, lines, candidates=["rom-7-1-25"])
    assert not any("他在講原文或文法" in p for p in res["problems"])


def test_reads_scripture_ignores_embedded_parenthetical_gloss():
    """Dallas Romans 4 U13 S0041: editorial Greek gloss inside verse quote must not break reads_scripture."""
    from backend.pipeline.chapter_slide_eval import Bible, reads_scripture

    text = "提前2:4 神願意萬人(πάντας ἀνθρώπους 所有的人)得救，明白真道。"
    assert reads_scripture(text, "1ti-2-4", Bible()) is True


def test_reads_scripture_normalizes_deity_pronouns():
    """Dallas Romans 5 U04 S0009: 祂/祢 in edited transcripts matches 他/你 in CUV."""
    from backend.pipeline.chapter_slide_eval import Bible, reads_scripture

    text = "十四到十五節：然而人未曾信祂，怎麼能求祂呢？"
    assert reads_scripture(text, "rom-10-14-15", Bible()) is True


def test_piecemeal_fallback_trims_leading_subset_mentions():
    """Dallas Romans 5 U04 S0034-S0039: earlier '以色列人' mentions must not hijack Rom 10:21 from S0039."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0034": "好，你看以色列人因為缺少信、不信，所以沒有得救。",
        "S0035": "以色列人不能硬辯說他們不知道，神把救恩計划啟示在舊約聖經裡面。",
        "S0039": "以色列人雖是悖逆頂嘴的百姓，神卻仍整天伸手招呼他們。",
    }
    placements, problems = _readings_for_slide(
        {"title": "福音條件已成就"}, source, {"rom-10-21"}, set(), Bible(), ask=lambda *a, **kw: {}
    )
    assert not problems
    assert ("S0039", "rom-10-21") in placements
    assert ("S0034", "rom-10-21") not in placements


def test_explicit_co_cited_verse_not_blocked_by_other_match_on_same_sentence():
    """Dallas Romans 5 U14 S0025: matching mrk-16-16 on S0025 must not suppress explicitly cited 1ti-2-4."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0019": "保羅所說的『以色列人雖多如海沙，得救的不過是剩下的餘數』（羅9:27），正說明多數以色列人因不信而未能承受救恩。",
        "S0025": "聖經明確指出『神願萬人得救』（提前2:4），但同時要求『信而受洗的必然得救』（可16:16），這兩者並行不悖。",
    }
    asked_keys = []

    def fake_ask(state, questions, *args, **kwargs):
        asked_keys.extend(questions.keys())
        return {}

    placements, problems = _readings_for_slide(
        {"title": "揀選與信心"}, source, {"rom-9-27", "1ti-2-4", "mrk-16-16"}, set(), Bible(), ask=fake_ask
    )
    assert not problems
    assert "1ti-2-4:S0025" in asked_keys
    assert ("S0025", "mrk-16-16") in placements
    assert ("S0025", "1ti-2-4") in placements


def test_stale_active_chapter_bare_verse_does_not_wipe_verbatim_match():
    """Dallas Romans 6 U07 S0302-S0303: stale ch.12 active bare verse must not wipe out verbatim rom-13-8."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0296": "羅馬書十二章第九節到二十一節就是談到政府的作用的前文，羅 12:9-21 『愛人不可虛假，惡要厭惡，善要親近。",
        "S0298": "你的仇敵若餓了，就給他吃；若渴了，就給他喝。",
        "S0302": "到了十三章第一節到七節，講到政府的作用。",
        "S0303": "然而到了第八節到第十節，政府的功用下面一段聖經又回歸到愛的教導，『凡事都不可虧欠人，唯有彼此相愛，要常以為虧欠。",
        "S0305": "愛是不加害於人的，所以愛就完全了律法。』",
    }
    placements, problems = _readings_for_slide(
        {"title": "在愛的環境中互動"},
        source,
        {"rom-12-9-10", "rom-12-20-21", "rom-13-8", "rom-13-10"},
        set(),
        Bible(),
        ask=lambda *a, **kw: {},
    )
    assert not problems
    assert ("S0303", "rom-13-8") in placements
    assert ("S0305", "rom-13-10") in placements


def test_piecemeal_fallback_trims_incidental_two_bigram_noise_before_strong_quote():
    """Dallas Romans 6 U05 S0051-S0056: incidental '也沒有' at S0051 must not hijack isa-53-9 from S0056."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0051": "聖經也沒有叫我們隨便接受，聖經也說你們要查考證據，你們說是神差你來，證據在哪裡？",
        "S0056": "又比如說耶穌他沒有犯罪，原本仇敵想要使耶穌死後與惡人同埋，可是以賽亞書五十三章講，耶穌根本沒有犯罪，口中沒有詭詐之言，結果他死的時候沒有與惡人同葬。",
    }
    placements, problems = _readings_for_slide(
        {"title": "以賽亞預言"}, source, {"isa-53-9"}, set(), Bible(), ask=lambda *a, **kw: {}
    )
    assert not problems
    assert ("S0056", "isa-53-9") in placements
    assert ("S0051", "isa-53-9") not in placements


def test_jev_questions_never_blocked_by_other_verse_match_or_bare_book():
    """Simplification invariant: heuristic matches on a sentence must never hide it from JEV."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0001": "馬可福音說信而受洗的必然得救，同時也說神願意萬人得救。",
    }
    asked = []

    def fake_ask(state, questions, *args, **kwargs):
        asked.extend(questions.keys())
        return {"1ti-2-4:S0001": "start"}

    placements, problems = _readings_for_slide(
        {"title": "並行經文"}, source, {"mrk-16-16", "1ti-2-4"}, set(), Bible(), ask=fake_ask
    )
    assert not problems
    assert "1ti-2-4:S0001" in asked
    assert ("S0001", "mrk-16-16") in placements
    assert ("S0001", "1ti-2-4") in placements


def test_point_timing_avoids_sentence_occupied_by_another_point_on_same_slide():
    """1 Cor (3) U04 S0187: point 5 at S0198 must prefer unoccupied S0199 over S0197 owned by point 4."""
    from backend.pipeline import chapter_slide_point_timing as pt

    lines = [
        {"id": "S0197", "start": 100.0, "text": "成聖跟不法是平行的，所以成聖就是狀態。"},
        {"id": "S0198", "start": 106.19, "text": "好，你看明講神造我們本不是要我們沾污污穢。"},
        {"id": "S0199", "start": 115.0, "text": "所以我們成了聖潔狀態。"},
    ]
    slides = [{
        "first": "S0197",
        "last": "S0199",
        "title": "聖潔是狀態",
        "points": [
            {"sentence": "S0197", "text": "成聖與不法平行，所以成聖也是狀態"},
            {"sentence": "S0198", "text": "帖前也把污穢與聖潔對照；污穢是狀態，聖潔也是"},
        ],
    }]

    def fake_ask(state, questions, *args, **kwargs):
        return {
            "0:whole:S0197": "full",
            "1:whole:S0197": "full",
            "1:whole:S0198": "none",
            "1:whole:S0199": "full",
        }

    results = pt.evaluate_points({"slides": slides, "source": lines}, fake_ask, model="test", max_bytes=100_000)
    assert results[0]["expected_sentence"] == "S0197"
    assert results[1]["expected_sentence"] == "S0199"
    adjs = pt.timing_adjustments(slides, lines, results)
    assert adjs == [{"slide": "S0197", "point": 1, "from": "S0198", "to": "S0199"}]


def test_reads_scripture_normalizes_cuv_orthographic_variants():
    """1 Cor (3) U10 S0032-S0033: modern 做 matches CUV 作 in 1co-9-19-21."""
    from backend.pipeline.chapter_slide_eval import Bible, reads_scripture

    assert reads_scripture("我甚至是自由的，沒有人轄制我，但我甘心做了眾人的僕人。", "1co-9-19-21", Bible()) is True
    assert reads_scripture("為要得更多的人：像猶太人，我就做猶太人；為要得猶太人。", "1co-9-19-21", Bible()) is True


def test_bare_chapter_verse_slugs_places_bookless_chapter_verse_in_single_book_slide():
    """1 Cor (3) U06 S0008: '第12章第一節論到屬靈的' in a 1co-only slide anchors 1co-12-1 at S0008."""
    from backend.pipeline.chapter_slide_scripture_timing import _readings_for_slide
    from backend.pipeline.chapter_slide_eval import Bible

    source = {
        "S0005": "論到你們信上所提的事。",
        "S0007": "論到祭偶像之物。",
        "S0008": "第12章第一節論到屬靈的。",
    }
    placements, problems = _readings_for_slide(
        {"title": "論到三個主題"},
        source,
        {"1co-7-1", "1co-8-1", "1co-12-1"},
        set(),
        Bible(),
        ask=lambda *a, **kw: {"1co-7-1:S0005": "start", "1co-8-1:S0007": "start"},
    )
    assert not problems
    assert ("S0008", "1co-12-1") in placements


def test_locate_readings_honors_explicit_writer_sentence_anchor():
    """Architectural anti-deadlock fix: when writer supplies a valid `sentence` inside the slide,
    locate_readings honors it directly without overwriting or silently dropping it."""
    from backend.pipeline import chapter_slides
    from backend.pipeline.chapter_slide_scripture_timing import locate_readings
    from backend.pipeline.chapter_slide_eval import Bible

    schema = chapter_slides.response_schema({
        "scope": "subunit", "schema_version": "chapter-slide-outline-context.v1", "claims": [],
    })
    sc_item = schema["properties"]["slides"]["items"]["properties"]["scriptures"]["items"]
    assert set(sc_item["required"]) == {"sentence", "ref"}
    assert "sentence" in sc_item["properties"]

    lines = [
        {"id": "S0107", "text": "說了這話就睡了。"},
        {"id": "S0108", "text": "掃羅也喜歡他被害，掃羅那時候還沒有悔改。"},
        {"id": "S0110", "text": "為什麼寫這裡『喜悅』是什麼意思？"},
    ]
    raw = [{
        "first": "S0107",
        "title": "司提反殉道",
        "scriptures": [{"ref": "使徒行傳 8:1", "sentence": "S0108"}],
    }]

    def fail_if_called(*args, **kwargs):
        raise AssertionError("JEV should not be called when writer explicitly anchored the verse")

    placed, problems = locate_readings(raw, lines, [], fail_if_called, bible=Bible())
    assert problems == []
    assert {"sentence": "S0108", "slug": "act-8-1"} in placed


def test_semantic_packet_attaches_local_cuv_scripture_texts_and_scopes_windows():
    """聖經與解經（二）U10 S0151: CUV splits Mark 9:43-44 and 9:45-46 differently from NIV/ESV;
    semantic_packet must attach local CUV scripture_texts so the reviewer does not reject CUV verse numbers."""
    from backend.pipeline import chapter_slide_eval as ev

    selection = {
        "decisions": [{"id": "P001", "keep": True}],
        "pieces": [{
            "id": "P001",
            "start": 0.0,
            "end": 9.0,
            "text": "倘若你一隻手叫你跌倒，就把它砍下來。你缺了肢體進入永生，強如有兩隻手落到地獄，入那不滅的火裏去。",
        }],
    }
    record = {
        "lecture": "test-lecture",
        "claim_context": {"scope": "subunit", "claims": []},
        "slides": [{
            "first": "S0001",
            "last": "S0002",
            "title": "平行法與詞義的關係",
            "points": [{"sentence": "S0002", "text": "進入永生與下地獄對照"}],
            "scriptures": [
                {"sentence": "S0001", "slug": "mrk-9-43"},
                {"sentence": "S0002", "slug": "mrk-9-44"},
            ],
        }],
    }
    packet = ev.semantic_packet(record, selection)
    assert "scripture_texts" in packet
    assert "倘若你一隻手叫你跌倒" in packet["scripture_texts"]["mrk-9-43"]
    assert "你缺了肢體進入永生" in packet["scripture_texts"]["mrk-9-44"]
    assert "scripture_texts" in packet["criteria"]["scripture"]

    # Window scoping keeps only slugs referenced in that window + context slides.
    slides = [
        {"first": f"S{i * 2 + 1:04d}", "last": f"S{i * 2 + 2:04d}", "title": f"t{i}", "points": [],
         "scriptures": [{"sentence": f"S{i * 2 + 1:04d}", "slug": "mrk-9-44"}] if i == 0 else
                       [{"sentence": f"S{i * 2 + 1:04d}", "slug": "mrk-9-47"}] if i == 9 else []}
        for i in range(10)
    ]
    win_packet = {
        **packet,
        "slides": slides,
        "source": [{"id": f"S{n:04d}", "text": "x"} for n in range(1, 21)],
        "scripture_texts": {"mrk-9-44": "你缺了肢體進入永生", "mrk-9-47": "倘若你一隻眼叫你跌倒"},
    }
    windows = ev.review_windows(win_packet, size=5)
    assert len(windows) == 2
    assert set(windows[0]["scripture_texts"]) == {"mrk-9-44"}
    assert set(windows[1]["scripture_texts"]) == {"mrk-9-47"}


def test_legacy_published_receipt_without_scripture_texts_still_verifies(tmp_path):
    """Published decks whose semantic-eval receipt predates scripture_texts must keep verifying."""
    import hashlib
    import json
    from backend.pipeline import chapter_slide_eval as ev

    selection = {
        "decisions": [{"id": "P001", "keep": True}],
        "pieces": [{
            "id": "P001",
            "start": 0.0,
            "end": 4.0,
            "text": "倘若你一隻手叫你跌倒，就把它砍下來。",
        }],
    }
    sel_path = tmp_path / "sel.json"
    sel_path.write_text(json.dumps(selection, ensure_ascii=False))
    from backend.pipeline import chapter_slide_point_timing, chapter_slides

    record = {
        "lecture": "legacy-lecture",
        "model": "gemini-3-pro",
        "decisions_sha256": hashlib.sha256(sel_path.read_bytes()).hexdigest(),
        "claim_context": {"scope": "subunit", "claims": []},
        "slides": [{
            "first": "S0001",
            "last": "S0001",
            "title": "舊版測試",
            "points": [{"sentence": "S0001", "text": "要點"}],
            "scriptures": [{"sentence": "S0001", "slug": "mrk-9-43"}],
        }],
    }
    source = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
    plan = chapter_slide_point_timing.make_plan(
        record,
        source,
        [{"slide": "S0001", "point": 0, "sentence": "S0001", "status": "correct", "evidence": "ok"}],
        "gemini-2.5-flash",
    )
    record[chapter_slide_point_timing.PLAN_KEY] = plan
    record["point_timing_adjustments"] = plan["adjustments"]
    slide_path = tmp_path / "slides.json"
    slide_path.write_text(json.dumps(record, ensure_ascii=False))

    # Build a legacy packet without scripture_texts and with the V1 scripture wording.
    current_packet = ev.semantic_packet(record, selection)
    assert "scripture_texts" in current_packet
    legacy_criteria = {**current_packet["criteria"], "scripture": ev._PUBLISHED_SUBUNIT_SCRIPTURE_V1}
    legacy_packet = {k: v for k, v in current_packet.items() if k != "scripture_texts"}
    legacy_packet["criteria"] = legacy_criteria

    raw_checks = [{"slide": "S0001", "criterion": k, "passed": True, "severity": "none", "evidence": "ok"}
                  for k in legacy_criteria]
    raw_response = {"checks": raw_checks}
    receipt = {
        "schema_version": ev.SEMANTIC_SCHEMA_VERSION,
        "slides_sha256": ev.semantic_slide_sha256(slide_path),
        "selection_sha256": hashlib.sha256(sel_path.read_bytes()).hexdigest(),
        "point_timing": plan,
        "checks": ev._assemble_checks(record["slides"], raw_checks, plan),
        "run": {
            "model": "claude-opus-4-6",
            "packet_sha256": ev._raw_sha256(legacy_packet),
            "criteria": legacy_criteria,
            "raw_response": raw_response,
            "raw_sha256": ev._raw_sha256(raw_response),
        },
    }
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False))

    assert ev.semantic_eval_problems(slide_path, sel_path, receipt_path, allow_published_policy=True) == []
    assert ev.semantic_eval_problems(slide_path, sel_path, receipt_path, allow_published_policy=False) != []


def test_evaluate_points_keeps_jev_confirmed_shared_compound_sentence():
    """專題講論：雜題 U08 S0034/S0035: multiple points anchored on one long compound sentence
    must NOT be evicted to earlier unrelated sentences when Jev confirms their current sentence."""
    from backend.pipeline import chapter_slide_point_timing as pt

    lines = [
        {"id": "S0033", "start": 3576.0, "end": 3582.8, "text": "乃是要把自己的百姓從罪惡裏救出來，使你能夠脫離罪的捆綁。"},
        {"id": "S0034", "start": 3582.8, "end": 3616.0, "text": "再看羅馬書六章十八節一樣你們既從罪裡得了釋放；羅馬書六章二十二節一樣你們既從罪裡得了釋放。"},
    ]
    slides = [{
        "first": "S0033", "last": "S0034", "title": "從罪得釋放",
        "points": [
            {"sentence": "S0034", "text": "羅馬六章十八節是使被罪捆住的人得釋放，並非宣告無罪。"},
            {"sentence": "S0034", "text": "羅馬六章二十二節同樣指實際脫離罪。"},
        ],
    }]

    def fake_ask(_state, questions):
        # Jev confirms BOTH S0033 and S0034 for both points.
        return {k: "full" for k in questions}

    results = pt.evaluate_points({"slides": slides, "source": lines}, fake_ask, model="test", max_bytes=100_000)
    assert all(r["status"] == "correct" and r["expected_sentence"] == "S0034" for r in results)


def test_evaluate_does_not_false_trigger_boilerplate_verse_before_next_sentence_quote():
    """專題講論：雜題 U11 S0003->S0004: lead-in summary matching next sentence's lev-17-10-12 (0.818)
    more strongly than lev-17-13 (0.727) must NOT falsely report unshown lev-17-13."""
    from backend.pipeline import chapter_slide_eval as ev

    slides = [{
        "first": "S0001", "last": "S0002", "title": "吃血問題與聖經應用",
        "points": [{"sentence": "S0001", "text": "神吩咐不可吃血"}],
        "scriptures": [{"sentence": "S0002", "slug": "lev-17-10-12"}],
    }]
    lines = [
        {"id": "U001", "start": 0.0, "end": 10.0, "text": "神吩咐以色列人或是寄居在他們中間的外人，不可吃血。"},
        {"id": "U002", "start": 10.0, "end": 25.0, "text": "利未記十七章第十節到第十二節這麼說：凡以色列家中的人，或是寄居在他們中間的外人，若吃什麼血，我必向那吃血的人變臉，把他從民中剪除。"},
    ]
    result = ev.evaluate(slides, lines, candidates=["lev-17-1-16"])
    assert not any("lev-17-13" in p for p in result["problems"])
