import json

import pytest

from backend.pipeline import chapter_listening_cuts as cuts
from backend.pipeline import listening_cut_evidence as evidence

CANDIDATE = {"paragraph": 28, "ordinal": 0, "text_sha256": "a" * 64, "interval": [300.0, 1100.0],
             "candidate_interval": [330.0, 1057.0], "id": "28-0",
             "expected_left": "把亂來當作信心來看，很可怕。", "expected_right": "可是耶穌在這裡所說的"}
SOURCE = {"transcript_sha256": "t" * 64, "audio_sha256": "u" * 64, "candidates": [CANDIDATE]}


def reviewer(located=("clear", 14.0, "clear", 14.5), verdict=("pass", "pass")):
    def call(prompt, schema, clips):
        if "locate the boundary" in prompt:
            ls, le, rs, re_ = located
            return {"joins": [{"id": "28-0",
                               "left": {"status": ls, "elapsed": le, "heard_retained": "很可怕", "note": ""},
                               "right": {"status": rs, "elapsed": re_, "heard_retained": "可是耶穌", "note": ""}}]}
        assert [label.rsplit("-", 1)[1] for label, _ in clips] == ["L", "LE", "RE", "R"]
        return {"joins": [{"id": "28-0", "left": verdict[0], "right": verdict[1], "left_heard": "把亂來當作信心來看，很可怕",
                           "right_heard": "可是耶穌在這裡所說的", "note": ""}]}
    return call


@pytest.fixture
def stub(monkeypatch, tmp_path):
    monkeypatch.setattr(evidence, "candidates", lambda root, title: SOURCE)
    monkeypatch.setattr(evidence, "clip", lambda media, start, length: b"RIFF")
    monkeypatch.setattr(cuts, "_source", lambda root, title: tmp_path / "audio.mp3")
    monkeypatch.setattr(cuts, "_duration", lambda path: (2000.0, {}))
    return tmp_path


def test_a_verified_cut_becomes_evidence_the_cut_feature_accepts(stub):
    out = stub / "out"
    assert evidence.produce(stub, "L", out, reviewer()) == {"held": 0, "cut": 1}
    report = json.loads((out / "decisions.json").read_text())
    [decision] = report["decisions"]
    assert decision["decision"] == "skip" and decision["interval"] == [330.0, 1057.5]
    # The existing verifier reads the file exactly as the 2011 evidence is read.
    assert cuts._verify_evidence({**report, "audio_sha256": "u" * 64, "transcript_sha256": "t" * 64}, out) == [
        {"interval": [330.0, 1057.5], "left": "亂來當作信心來看，很可怕", "right": "可是耶穌在這裡所說的"}]


@pytest.mark.parametrize("located, verdict", [
    (("unclear", 14.0, "clear", 14.5), ("pass", "pass")),   # a side the audio does not settle
    (("clear", 14.0, "edge", 0.0), ("pass", "pass")),        # the clip begins inside the deletion
    (("clear", 14.0, "clear", 14.5), ("pass", "fail")),      # the located cut loses a retained word
    (("clear", 14.0, "clear", 14.5), ("unclear", "pass")),
    (("clear", 14.0, "clear", 40.0), ("pass", "pass")),      # a time outside the clip
])
def test_any_doubt_leaves_the_deletion_held(stub, located, verdict):
    out = stub / "out"
    assert evidence.produce(stub, "L", out, reviewer(located, verdict)) == {"held": 1, "cut": 0}
    [decision] = json.loads((out / "decisions.json").read_text())["decisions"]
    assert decision["decision"] == "hold" and "evidence_file" not in decision
    assert not list(out.glob("proof-*.json"))


def test_a_reply_that_omits_the_deletion_holds_it(stub):
    out = stub / "out"
    assert evidence.produce(stub, "L", out, lambda prompt, schema, clips: {"joins": []}) == {"held": 1, "cut": 0}


def test_a_cut_shorter_than_the_threshold_is_not_proposed(stub):
    short = lambda prompt, schema, clips: ({"joins": [{"id": "28-0",
        "left": {"status": "clear", "elapsed": 14.0, "heard_retained": "x", "note": ""},
        "right": {"status": "clear", "elapsed": 14.0, "heard_retained": "y", "note": ""}}]}
        if "locate the boundary" in prompt else None)
    # right window starts at 1057 - 14, left at 330 - 14: the located span is long, so shrink the candidate
    SOURCE["candidates"][0]["candidate_interval"] = [330.0, 340.0]
    try:
        assert evidence.locate(SOURCE["candidates"][0], stub / "a.mp3", 2000.0, short) is None
    finally:
        SOURCE["candidates"][0]["candidate_interval"] = [330.0, 1057.0]


def test_conservative_splice_only_saves_the_independently_rechecked_interval(stub):
    candidate = {**CANDIDATE, "deleted_head": "開頭", "deleted_tail": "結尾"}
    verdicts = iter(["fail", "pass"])

    def check(prompt, schema, clips):
        return {"joins": [{"id": candidate["id"], "left": next(verdicts), "right": "pass",
                           "left_heard": "也會講", "right_heard": "猶太人"}]}

    result = evidence.verify(candidate, [300, 330], stub / "audio", check)
    assert result["interval"] == [300.8, 330]


def test_locate_accepts_recording_end_with_trailing_silence(stub):
    candidate = {
        **CANDIDATE,
        "id": "1408-1",
        "candidate_interval": [1982.0, 1999.2],
        "expected_left": "把這個搞清楚了。",
        "expected_right": "",
        "deleted_head": "好。這句話很重要",
        "deleted_tail": "我要怎麼做呢？",
    }

    def rev(prompt, schema, clips):
        return {"joins": [{"id": "1408-1",
                           "left": {"status": "clear", "elapsed": 14.0, "heard_retained": "把這個搞清楚了", "note": ""},
                           "right": {"status": "unclear", "elapsed": 0.0, "heard_retained": "", "note": "end of file"}}]}

    located = evidence.locate(candidate, stub / "audio.mp3", 2000.0, rev)
    assert located is not None
    assert located["interval"] == [1982.0, 2000.0]


def test_locate_accepts_recording_start_with_leading_silence(stub):
    candidate = {
        **CANDIDATE,
        "id": "1-0",
        "candidate_interval": [1.5, 25.0],
        "expected_left": "",
        "expected_right": "我們開始看馬太福音。",
        "deleted_head": "大家早安",
        "deleted_tail": "好我們開始",
    }

    def rev(prompt, schema, clips):
        return {"joins": [{"id": "1-0",
                           "left": {"status": "unclear", "elapsed": 0.0, "heard_retained": "", "note": "start of file"},
                           "right": {"status": "clear", "elapsed": 14.0, "heard_retained": "我們開始", "note": ""}}]}

    located = evidence.locate(candidate, stub / "audio.mp3", 2000.0, rev)
    assert located is not None
    assert located["interval"] == [0.0, 25.0]


def test_gap_adjusted_bounds_covers_hard_deleted_speech_before_and_after():
    row = {
        "index": 560,
        "start_index": 560,
        "end_index": 564,
        "text": "可能啊很大量或然率很高啊。~~把英文寫出來概率。~~耶穌用五個餅兩條魚。",
    }
    cues = {
        560: {"index": 560, "start_ms": 1210_000, "end_ms": 1216_000, "text": "可能啊很大量或然率很高啊"},
        561: {"index": 561, "start_ms": 1216_000, "end_ms": 1348_000, "text": "硬刪除的一百多秒內容"},
        562: {"index": 562, "start_ms": 1348_000, "end_ms": 1373_000, "text": "把英文寫出來概率"},
        563: {"index": 563, "start_ms": 1373_000, "end_ms": 1390_000, "text": "耶穌用五個餅兩條魚"},
        564: {"index": 564, "start_ms": 1390_000, "end_ms": 1396_000, "text": "餵養五千個男大人"},
    }
    marks = cuts._playback_marks(row["text"])
    bounds, left_gap, right_gap = evidence._gap_adjusted_bounds(row, marks, 0, cues, 2000.0, [1348.0, 1373.0])
    assert bounds == [1216.0, 1373.0]
    assert left_gap is True
    assert right_gap is False

    # Closing soft deletion with hard-deleted tail in the same paragraph extends right to paragraph end.
    row_tail = {
        "index": 1293,
        "start_index": 1293,
        "end_index": 1295,
        "text": "~~我跟你們講一個故事夠了。~~",
    }
    cues_tail = {
        1293: {"index": 1293, "start_ms": 3545_000, "end_ms": 3745_000, "text": "我跟你們講一個故事夠了"},
        1294: {"index": 1294, "start_ms": 3745_000, "end_ms": 3795_000, "text": "硬刪除的五十秒結尾"},
        1295: {"index": 1295, "start_ms": 3795_000, "end_ms": 3795_147, "text": "真的"},
    }
    marks_tail = cuts._playback_marks(row_tail["text"])
    bounds2, left_gap2, right_gap2 = evidence._gap_adjusted_bounds(
        row_tail, marks_tail, 0, cues_tail, 3971.8, [3545.0, 3745.0])
    assert bounds2 == [3545.0, 3795.147]
    assert left_gap2 is False
    assert right_gap2 is True


def test_verified_short_deletion_emits_keep_decision_accepted_by_cuts(stub):
    out = stub / "out"
    SOURCE["candidates"][0]["candidate_interval"] = [330.0, 340.0]
    try:
        assert evidence.produce(stub, "L", out, reviewer(located=("clear", 14.0, "clear", 14.0))) == {"held": 0, "cut": 0}
        report = json.loads((out / "decisions.json").read_text())
        [decision] = report["decisions"]
        assert decision["decision"] == "keep"
        assert decision["interval"] == [330.0, 340.0]
        assert cuts._verify_evidence({**report, "audio_sha256": "u" * 64, "transcript_sha256": "t" * 64}, out) == []
    finally:
        SOURCE["candidates"][0]["candidate_interval"] = [330.0, 1057.0]


def test_mid_lecture_empty_left_silence_boundary_allows_zero_elapsed_and_passes_verify(stub):
    candidate = {
        **CANDIDATE,
        "id": "1582-0",
        "candidate_interval": [3965.133, 3997.892],
        "expected_left": "",
        "expected_right": "我們來看，摩西律法是神和以色列所立的約。",
        "deleted_head": "好，我們時間到了啊。",
        "deleted_tail": "好，你看，我看一下這裡。",
    }

    def rev(prompt, schema, clips):
        if "Locate a safe splice" in prompt:
            assert "mid-lecture" in prompt or "break/silence" in prompt
            return {"joins": [{"id": "1582-0",
                               "left": {"status": "clear", "elapsed": 0.0, "heard_retained": "", "note": "silence"},
                               "right": {"status": "clear", "elapsed": 20.5, "heard_retained": "我們來看", "note": ""}}]}
        assert "no retained speech expected before this deletion" in prompt
        return {"joins": [{"id": "1582-0", "left": "pass", "right": "pass",
                           "left_heard": "", "right_heard": "我們來看", "note": ""}]}

    located = evidence.locate(candidate, stub / "audio.mp3", 5000.0, rev, allow_short=True)
    assert located is not None
    assert located["interval"][0] == round(3965.133 - evidence.LOCATE_BEFORE, 3)
    checked = evidence.verify(candidate, located["interval"], stub / "audio.mp3", rev)
    assert checked is not None and checked["right_heard"] == "我們來看"
