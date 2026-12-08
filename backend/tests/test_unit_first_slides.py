"""Tests for #959: unit-first multi-recording slide generation and incremental revision window eval."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from backend.pipeline import chapter_series_slide_preview, chapter_slide_eval, chapter_slides


def test_recording_boundary_guard_rejects_cross_recording_slide():
    from backend.pipeline.chapter_material import resolve_chapter

    chapter = resolve_chapter("mat-20-1-34")
    kept = [
        {"id": "U001", "source_id": "L1", "start": 0.0, "end": 5.0, "text": "第一堂第一句。",
         "sentences": [{"start": 0.0, "end": 5.0, "text": "第一堂第一句。"}]},
        {"id": "U002", "source_id": "L2", "start": 10.0, "end": 15.0, "text": "第二堂第一句。",
         "sentences": [{"start": 10.0, "end": 15.0, "text": "第二堂第一句。"}]},
    ]
    ctx = {
        "schema_version": "chapter-slide-outline-context.v1",
        "scope": "subunit",
        "unit_mode": True,
        "recording_boundaries": ["S0002"],
        "claims": [],
    }
    crossing_raw = [{
        "first": "S0001",
        "title": "跨堂合併張",
        "points": [{"sentence": "S0001", "text": "第一堂要點", "source": "C1"}],
        "verses": "",
        "scriptures": [],
        "inline_notes": [],
    }]
    problems, _, _ = chapter_slides.checked(crossing_raw, kept, chapter, claim_context=ctx)
    assert any("錄音邊界" in p and "S0002" in p for p in problems)


def test_split_unit_by_source_preserves_legacy_and_splits_unit_mode():
    # Legacy single-recording selection passes through unchanged.
    legacy_sel = {"lecture": "L1", "source_id": "L1", "pieces": [], "decisions": []}
    legacy_slides = {"lecture": "L1", "slides": []}
    assert chapter_series_slide_preview._split_unit_by_source(legacy_sel, legacy_slides) == [(legacy_sel, legacy_slides)]

    # Unified multi-recording unit splits cleanly into per-recording (selection, slides) with remapped S-IDs.
    unit_sel = {
        "schema_version": "chapter_exposition_decisions_v1",
        "unit_mode": True,
        "passage": "mat-20-1-34",
        "lecture": "U008",
        "source_id": "U008",
        "sources": [
            {"source_id": "L1", "transcript_file": "L1.json", "transcript_sha256": "a" * 64,
             "first_sentence": "S0001", "last_sentence": "S0002"},
            {"source_id": "L2", "transcript_file": "L2.json", "transcript_sha256": "b" * 64,
             "first_sentence": "S0003", "last_sentence": "S0004"},
        ],
        "pieces": [
            {"id": "U001", "source_id": "L1", "start": 0.0, "end": 10.0, "text": "甲。乙。",
             "sentences": [{"start": 0.0, "end": 5.0, "text": "甲。"}, {"start": 5.0, "end": 10.0, "text": "乙。"}]},
            {"id": "U002", "source_id": "L2", "start": 0.0, "end": 10.0, "text": "丙。丁。",
             "sentences": [{"start": 0.0, "end": 5.0, "text": "丙。"}, {"start": 5.0, "end": 10.0, "text": "丁。"}]},
        ],
        "decisions": [
            {"id": "U001", "keep": True, "verses": ["mat-20-1-16"], "kind": "釋經"},
            {"id": "U002", "keep": True, "verses": ["mat-20-1-16"], "kind": "釋經"},
        ],
    }
    unit_slides = {
        "lecture": "U008",
        "slides": [
            {"first": "S0001", "last": "S0002", "title": "第一堂",
             "points": [{"sentence": "S0002", "text": "點一"}], "scriptures": [], "verses": ["mat-20-1-16"]},
            {"first": "S0003", "last": "S0004", "title": "第二堂",
             "points": [{"sentence": "S0004", "text": "點二"}], "scriptures": [], "verses": ["mat-20-1-16"]},
        ],
        "point_timing_adjustments": [
            {"slide": "S0003", "point": 0, "from": "S0004", "to": "S0003"},
        ],
        "claim_context": {"claims": []},
    }
    split = chapter_series_slide_preview._split_unit_by_source(unit_sel, unit_slides)
    assert len(split) == 2
    sel1, sl1 = split[0]
    sel2, sl2 = split[1]
    assert sel1["source_id"] == "L1" and sel2["source_id"] == "L2"
    assert sl1["slides"][0]["first"] == "S0001" and sl1["slides"][0]["last"] == "S0002"
    assert sl2["slides"][0]["first"] == "S0001" and sl2["slides"][0]["last"] == "S0002"
    assert sl2["slides"][0]["points"][0]["sentence"] == "S0002"
    assert sl2["point_timing_adjustments"] == [{"slide": "S0001", "point": 0, "from": "S0002", "to": "S0001"}]


def test_reusable_passed_windows_inherits_only_fully_passed_matching_windows(tmp_path: Path):
    prev_receipt = tmp_path / "prev.semantic-eval.json"
    criteria = {"faithfulness": "f", "coverage": "c"}
    w1_raw = {"status": "SUCCESS", "structured_output": {"checks": [
        {"slide": "S0001", "criterion": "faithfulness", "passed": True, "severity": "none", "evidence": "ok"},
    ]}}
    w2_raw = {"status": "SUCCESS", "structured_output": {"checks": [
        {"slide": "S0010", "criterion": "faithfulness", "passed": False, "severity": "major", "evidence": "bad"},
    ]}}
    prev_receipt.write_text(json.dumps({
        "run": {
            "model": "gemini-4-neon-high",
            "criteria": criteria,
            "window_packets": ["sha_w1", "sha_w2"],
            "raw_response": {"windows": [w1_raw, w2_raw]},
        }
    }))

    prev_sha, reusable = chapter_slide_eval._reusable_passed_windows(
        prev_receipt, model="gemini-4-neon-high", criteria=criteria
    )
    assert prev_sha == hashlib.sha256(prev_receipt.read_bytes()).hexdigest()
    assert "sha_w1" in reusable
    assert "sha_w2" not in reusable  # Failed window must NEVER be inherited.

    # Different model or different criteria must NEVER inherit.
    _, diff_model = chapter_slide_eval._reusable_passed_windows(
        prev_receipt, model="claude-opus-5-5", criteria=criteria
    )
    assert diff_model == {}
    _, diff_criteria = chapter_slide_eval._reusable_passed_windows(
        prev_receipt, model="gemini-4-neon-high", criteria={"faithfulness": "changed", "coverage": "c"}
    )
    assert diff_criteria == {}


def test_inline_note_invalid_scripture_slug_returns_problem_instead_of_raising():
    from backend.pipeline.chapter_material import resolve_chapter

    chapter = resolve_chapter("mat-26-1-75")
    kept = [
        {"id": "U001", "start": 0.0, "end": 5.0, "text": "保羅在哥林多前書十章三十三節說。",
         "sentences": [{"start": 0.0, "end": 5.0, "text": "保羅在哥林多前書十章三十三節說。"}]},
    ]
    slides = [
        {
            "first": "S0001",
            "title": "測試標題",
            "verses": "26:28",
            "points": [{"sentence": "S0001", "text": "第一條要點。"}],
            "scriptures": [],
            "inline_notes": [
                {"sentence": "S0001", "scripture": "cor1-10-33", "verse": 33, "span": "益處", "note": "原文意思"}
            ],
        }
    ]
    problems, _, _ = chapter_slides.check(slides, kept, chapter)
    assert any("cor1-10-33" in p for p in problems)


def test_inline_note_span_mismatch_includes_cuv_verse_text_hint():
    from backend.pipeline.chapter_material import resolve_chapter

    chapter = resolve_chapter("mat-24-1-51")
    kept = [
        {"id": "U001", "start": 0.0, "end": 5.0, "text": "馬太福音二十四章四十二節說你們要警醒。",
         "sentences": [{"start": 0.0, "end": 5.0, "text": "馬太福音二十四章四十二節說你們要警醒。"}]},
    ]
    slides = [
        {
            "first": "S0001",
            "title": "警醒",
            "verses": "24:42",
            "points": [{"sentence": "S0001", "text": "要警醒。"}],
            "scriptures": [{"sentence": "S0001", "ref": "太24:42"}],
            "inline_notes": [
                {"sentence": "S0001", "scripture": "mat-24-42", "verse": 42, "span": "你們要警醒", "note": "原文意思"}
            ],
        }
    ]
    problems, _, _ = chapter_slides.check(slides, kept, chapter)
    assert any("儆醒" in p and "該節和合本原文" in p for p in problems)


def test_evaluate_multi_verse_reading_covered_by_same_chapter_shown_range():
    kept = [
        {"id": "U001", "start": 0.0, "end": 8.0,
         "text": "民要攻打民，國要攻打國……」飢荒，地震，這都是災難，(θλίψις)災難的起頭。",
         "sentences": [{"start": 0.0, "end": 8.0,
                        "text": "民要攻打民，國要攻打國……」飢荒，地震，這都是災難，(θλίψις)災難的起頭。"}]},
    ]
    slides = [
        {
            "first": "S0001",
            "title": "災難的起頭",
            "points": [{"sentence": "S0001", "text": "災難（θλίψις）的起頭指整段時期。"}],
            "scriptures": [{"sentence": "S0001", "slug": "mat-24-7-8"}],
        }
    ]
    res = chapter_slide_eval.evaluate(slides, kept, candidates=["mat-24-1-51", "mrk-13-1-37"])
    assert res["problems"] == []


def test_argument_one_slide_case_dropped_when_crossing_diagram_or_recording_boundary():
    from backend.pipeline import chapter_slide_cases

    ctx = {
        "recording_boundaries": ["S0100"],
        "diagram_spans": [{"sha256": "a" * 64, "first": "S0033", "last": "S0056"}],
        "argument_cases": [
            {"owner": "argument", "kind": "one_slide", "from": "S0039", "to": "S0079", "why": "crosses diagram"},
            {"owner": "argument", "kind": "one_slide", "from": "S0090", "to": "S0110", "why": "crosses recording"},
            {"owner": "argument", "kind": "one_slide", "from": "S0035", "to": "S0050", "why": "stays inside diagram"},
        ],
    }
    cases = chapter_slide_cases.cases_for("nonexistent-lecture", context=ctx)
    assert [c["why"] for c in cases] == ["stays inside diagram"]


def test_evaluate_ignores_transcript_editor_note_for_original_language_check():
    kept = [
        {"id": "U001", "start": 0.0, "end": 5.0,
         "text": "（註：此處牧師引用意思，原文為「因為不知道你們的主是哪一天來到」）所以我不能告訴你什麼時候再來。",
         "sentences": [{"start": 0.0, "end": 5.0,
                        "text": "（註：此處牧師引用意思，原文為「因為不知道你們的主是哪一天來到」）所以我不能告訴你什麼時候再來。"}]},
    ]
    slides = [
        {
            "first": "S0001",
            "title": "警醒預備",
            "points": [{"sentence": "S0001", "text": "主再來的日子無法預知，須隨時預備。"}],
            "scriptures": [],
        }
    ]
    res = chapter_slide_eval.evaluate(slides, kept, candidates=[])
    assert res["problems"] == []


def test_reads_scripture_matches_multi_verse_reading_across_range():
    bible = chapter_slide_eval.Bible()
    sentence = "「在那些日子，那災難以後，日頭要變黑了，月亮也不放光，眾星要從天上墜落，天勢都要震動。"
    assert chapter_slide_eval.reads_scripture(sentence, "mrk-13-24-27", bible) is True


def test_window_inheritance_skips_malformed_previous_window_checks():
    expected = {("S0183", "faithfulness"), ("S0202", "faithfulness"), ("S0202", "argument-3")}
    malformed = [
        {"slide": "S0183", "criterion": "faithfulness", "passed": True, "evidence": "ok"},
        {"slide": "S0202", "criterion": "faithfulness", "passed": True, "evidence": "ok"},
        {"slide": "S0183", "criterion": "argument-3", "passed": True, "evidence": "wrong slide"},
    ]
    assert chapter_slide_eval._receipt_checks(malformed, expected) != []


def test_evaluate_recognizes_plural_suffix_grammar_point():
    kept = [
        {"id": "U001", "start": 0.0, "end": 5.0,
         "text": "希伯來文神的名字 אֱלֹהִים 是複數。",
         "sentences": [{"start": 0.0, "end": 5.0, "text": "希伯來文神的名字 אֱלֹהִים 是複數。"}]},
    ]
    slides = [
        {
            "first": "S0001",
            "title": "猶太用語",
            "points": [{"sentence": "S0001", "text": "Elohim 的複數及 -im 後綴強調神的大能。"}],
            "scriptures": [],
        }
    ]
    res = chapter_slide_eval.evaluate(slides, kept, candidates=[])
    assert res["problems"] == []


def test_reads_scripture_matches_multi_verse_reading_across_range():
    bible = chapter_slide_eval.Bible()
    sentence = "「在那些日子，那災難以後，日頭要變黑了，月亮也不放光，眾星要從天上墜落，天勢都要震動。"
    assert chapter_slide_eval.reads_scripture(sentence, "mrk-13-24-27", bible) is True


def test_window_inheritance_skips_malformed_previous_window_checks():
    expected = {("S0183", "faithfulness"), ("S0202", "faithfulness"), ("S0202", "argument-3")}
    malformed = [
        {"slide": "S0183", "criterion": "faithfulness", "passed": True, "evidence": "ok"},
        {"slide": "S0202", "criterion": "faithfulness", "passed": True, "evidence": "ok"},
        {"slide": "S0183", "criterion": "argument-3", "passed": True, "evidence": "wrong slide"},
    ]
    assert chapter_slide_eval._receipt_checks(malformed, expected) != []


def test_review_windows_splits_oversized_packet_by_max_bytes():
    """Packets exceeding max_bytes split recursively even when slide count <= WINDOW_SLIDES."""
    slides = [
        {"first": f"S{i:04d}", "last": f"S{i:04d}", "points": [{"text": f"p{i}", "source": f"C{i}"}]}
        for i in range(1, 7)
    ]
    source = [{"id": f"S{i:04d}", "text": "講員原話內容" * 60} for i in range(1, 7)]
    packet = {"criteria": {"faithfulness": "f"}, "source": source, "slides": slides}

    assert chapter_slide_eval.review_windows(packet, size=8, max_bytes=None) == []
    windows = chapter_slide_eval.review_windows(packet, size=8, max_bytes=3_000)
    assert len(windows) >= 2
    covered = [s["first"] for w in windows for s in w["slides"]]
    assert covered == [s["first"] for s in slides]


def test_recording_edit_returns_none_when_script_published_missing(tmp_path):
    """Lectures with no script_published file (zero soft-deletions) must return None, not crash."""
    from backend.pipeline import chapter_preview_audio

    result = chapter_preview_audio.recording_edit(tmp_path, "Rev Wang-5-Sunday-March 18 2007")
    assert result is None


def test_reads_scripture_matches_embedded_verbatim_clause_and_greek_order():
    bible = chapter_slide_eval.Bible()
    # Embedded verbatim CUV clause inside a longer spoken sentence without quotation marks (2007 U18 S0111)
    s_clause = "有錢的人在一個花園裏面自己所做的一個大的墳墓，他們就把它擺在那，然後呢什麼，又把大石頭滾到墓門口就去了。"
    assert chapter_slide_eval.reads_scripture(s_clause, "mat-27-60", bible) is True
    # Multi-verse reading in Greek word order (2007 U17 S0058: 41 matching bigrams)
    s_greek = (
        "忽然殿裡的幔子裂為從上至下兩半，地也震動，磐石也崩裂，墳墓也開了，"
        "許多已睡的聖徒的身體，已睡的聖體由起來的，他們出來從墳墓裏，他的復活以後，進入聖城，向許多人顯現。"
    )
    assert chapter_slide_eval.reads_scripture(s_greek, "mat-27-51-53", bible) is True
    # Short 9-bigram verbatim CUV clause (2007 U31 S0220)
    assert chapter_slide_eval.reads_scripture("我已將你的名指示他們了，可是還什麼？", "jhn-17-26", bible) is True
    # Paraphrase without verbatim clause must still return False
    assert chapter_slide_eval.reads_scripture("抹大拉的瑪麗亞還有幾個婦人看到墳墓在哪裡。", "mat-27-61", bible) is False


def test_preview_transcript_path_falls_back_to_script_review(tmp_path):
    from backend.pipeline import chapter_series_slide_preview as preview

    review = tmp_path / "script_review" / "Rev Wang-5-Sunday-March 18 2007.json"
    review.parent.mkdir(parents=True, exist_ok=True)
    review.write_text('{"script": []}', encoding="utf-8")
    assert preview._transcript_path(tmp_path, "Rev Wang-5-Sunday-March 18 2007") == review


def test_preview_ensure_media_available_links_transcript_review_playback(tmp_path):
    from backend.pipeline import chapter_series_slide_preview as preview, original_audio_index as audio

    data_root = tmp_path / "web" / "data"
    title = "2014-04-18 羅馬書引論"
    src = data_root / "transcript_review" / title / "playback.mp3"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"ID3fake-mp3-data")
    src.chmod(0o600)

    assert audio.media_file(data_root, title) is None
    preview._ensure_media_available(data_root, title)
    found = audio.media_file(data_root, title)
    assert found is not None
    dest, kind = found
    assert kind == "audio"
    assert dest.read_bytes() == b"ID3fake-mp3-data"
    assert (dest.stat().st_mode & 0o777) == 0o644
