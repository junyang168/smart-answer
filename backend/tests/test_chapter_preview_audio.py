import json

import pytest

from backend.pipeline import chapter_preview_audio as audio


def test_preview_uses_edited_media_and_source_clock(monkeypatch):
    row = {"transcript_id": "lecture", "stretches": [{"start": 30, "end": 50}],
           "media_url": "original.mp3", "transcript": [{"at": 30, "end": 33, "text": "保留"}],
           "slides": [{"at": 30, "seconds": 20, "points": [{"at": 33}]}]}
    edit = {"clock": [{"start": 25, "end": 60, "media_start": 5}], "media": "listening-cut-test.mp3",
            "excluded": [[5, 25]], "audio_sha256": "source", "decisions": []}
    monkeypatch.setattr(audio, "recording_edit", lambda *_: edit)
    index = {"sections": [{"sermons": [row]}]}
    projected = audio.project(index, None)
    result = projected["sections"][0]["sermons"][0]
    assert result["media_url"] == "/web/video/listening-cut-test.mp3"
    assert result["stretches"][0]["media_start"] == 10
    assert result["slides"][0]["points"] == [{"at": 33}]
    assert audio.project(projected, None) == projected


def test_hold_keeps_original_audio_uncut_and_does_not_block(tmp_path, monkeypatch, caplog):
    row = {"transcript_id": "lecture", "stretches": [{"start": 1, "end": 10}],
           "media_url": "original.mp3", "transcript": [{"at": 2, "end": 5, "text": "保留"}],
           "slides": [{"at": 1, "seconds": 9, "points": [{"at": 2}]}]}
    index = {"selection_preview": True, "sections": [{"sermons": [row]}]}
    monkeypatch.setattr(audio, "recording_edit", lambda *_: {
        "decisions": [{"decision": "hold", "interval": [3, 21]}],
        "excluded": [],
    })
    with caplog.at_level("WARNING"):
        projected = audio.project(index, None)
    assert projected["sections"][0]["sermons"][0]["media_url"] == "original.mp3"
    assert projected["sections"][0]["sermons"][0]["stretches"] == [{"start": 1, "end": 10}]
    assert any("keeping 1 held audio boundary" in rec.message for rec in caplog.records)


def test_caption_begins_at_verified_reentry_after_a_cut():
    line = {"at": 2, "end": 35, "text": "我們來看，耶穌先明講。"}
    seam = {"interval": [4, 23], "left": "什麼意思", "right": "我們來看"}
    assert audio.cuts._split_captions([line], [seam]) == ([{**line, "at": 23}], False)


def test_refresh_of_identical_serialized_version_keeps_its_file(tmp_path, monkeypatch):
    row = {"transcript_id": "T", "stretches": [], "slides": [], "transcript": []}
    index = {"selection_preview": True, "sections": [{"sermons": [row]}], "ranges": [[1, 2]]}
    snapshot = {"playback": index}
    version = audio.digest(snapshot)
    path = tmp_path / (version + ".json")
    path.write_text(json.dumps({**snapshot, "version": version}))
    monkeypatch.setattr(audio, "preview_root", lambda _: tmp_path)
    monkeypatch.setattr(audio, "project", lambda original, _: {**original, "ranges": [(1, 2)]})
    assert audio.refresh_snapshot(None, path) == version
    assert path.exists()


def test_title_survives_cut_when_its_point_is_in_the_next_stretch():
    row = {"stretches": [{"start": 8, "end": 16}, {"start": 17, "end": 30}],
           "slides": [{"at": 8, "seconds": 22, "title": "段落標題", "points": [{"at": 20}]}]}
    edit = {"clock": [{"start": 10, "end": 30, "media_start": 0}], "media": "clip",
            "excluded": [[0, 10]], "audio_sha256": "source"}
    shown = audio.cuts._project_row(row, edit)["slides"]
    assert [(slide["at"], slide["points"]) for slide in shown] == [(10, []), (17, [{"at": 20}])]


def test_projected_caption_clamps_rounding_inversion_so_playback_stays_valid():
    """Dallas Romans 4 U11: 10ms retimer rounding inversion (at=2064.9, end=2064.89) must not fail seam check."""
    row = {
        "stretches": [{"start": 2060.0, "end": 2070.0}],
        "transcript": [{"at": 2064.9, "end": 2064.89, "text": "我舉例來說，"}],
    }
    edit = {
        "clock": [{"start": 2060.0, "end": 2070.0, "media_start": 0.0}],
        "media": "listening-cut-test.mp3",
        "excluded": [[0.0, 10.0]],
        "audio_sha256": "source",
    }
    proj = audio.cuts._project_row(row, edit)
    assert proj["transcript"][0]["end"] == 2064.9
    assert audio.cuts.playback_problems({"sermons": [proj]}) == []


def test_mp3_source_clock_retains_gaps_between_audio_frames(tmp_path):
    import subprocess

    import shutil
    if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg and ffprobe")
    source = tmp_path / "frames.mka"
    target = tmp_path / "cut.mp3"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "sine=duration=4:sample_rate=44100", "-af", "aselect='not(between(t,1,1.3))'",
                    "-c:a", "pcm_s16le", str(source)], check=True)
    audio.cuts._encode(source, target, audio.cuts.retained_clock([[2, 3]], 4), False)
    assert audio.cuts._duration(target)[0] == pytest.approx(3, abs=audio.cuts.TOLERANCE)
