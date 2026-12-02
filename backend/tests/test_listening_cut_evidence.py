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
