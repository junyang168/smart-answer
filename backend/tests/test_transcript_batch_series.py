"""Tests for series-ordered four-pool batch transcription scheduler (#957)."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from backend.pipeline import transcript_batch_series as batch
from backend.pipeline import transcript_gemini_audio as audio
from backend.pipeline.slide_change_pilot import read_json, save_json


def test_build_series_queue_orders_by_series_and_protects_published_and_edited(tmp_path):
    data_root = tmp_path / "data"
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    for name in ("s1.mp3", "s2.mp3", "u1.mp3"):
        (media_dir / name).write_bytes(b"audio")

    save_json(data_root / "config" / "sermon.json", [
        {"item": "u1", "status": "ready", "title": "Ungrouped"},
        {"item": "pub1", "status": "published", "title": "Published"},
        {"item": "pub_file", "status": "ready", "title": "HasPublishedFile"},
        {"item": "preview_1（字幕對齊預覽）", "status": "ready", "title": "Preview"},
        {"item": "s2", "status": "assigned", "title": "Second"},
        {"item": "s1", "status": "processing", "title": "First"},
    ])
    save_json(data_root / "script_published" / "pub_file.json", [{"index": "1", "text": "已發布"}])
    save_json(data_root / "config" / "sermon_series.json", [
        {"id": "series-a", "title": "Series A", "sermons": ["pub1", "pub_file", "s1", "s2"]},
    ])
    save_json(data_root / "transcript_review" / "s2" / "context.json", {"revision": 3})

    queue = batch.build_series_queue(
        data_root,
        media_search_dirs=(media_dir,),
        ingest_map={},
    )
    assert [q["item"] for q in queue] == ["s1", "s2", "u1"]
    assert queue[0]["series_id"] == "series-a"
    assert queue[0]["has_human_edits"] is False
    assert queue[1]["has_human_edits"] is True
    assert queue[2]["series_id"] == "__ungrouped__"


def test_run_series_batch_executes_stages_isolates_failures_and_caps_codex(tmp_path, monkeypatch):
    media_a = tmp_path / "a.mp3"
    media_b = tmp_path / "b.mp3"
    media_a.write_bytes(b"a")
    media_b.write_bytes(b"b")
    out_root = tmp_path / "out"

    queue = [
        {"item": "a", "slug": "a-1", "title": "A", "status": "ready", "series_id": "s1", "series_title": "S1", "series_position": 0, "has_human_edits": False, "media_path": str(media_a)},
        {"item": "b", "slug": "b-2", "title": "B", "status": "ready", "series_id": "s1", "series_title": "S1", "series_position": 1, "has_human_edits": False, "media_path": str(media_b)},
    ]

    with pytest.raises(ValueError, match="2 concurrent workers"):
        batch.run_series_batch(queue, out_root, codex_workers=3)

    calls = []

    def fake_run(cues, media, out, *, through=None, **kwargs):
        calls.append((media.name, through, kwargs.get("refine_mode"), kwargs.get("flash_transport"), kwargs.get("sol_transport")))
        if media.name == "b.mp3" and through == "flash":
            raise RuntimeError("transient flash failure")
        if through == "layout":
            save_json(out / "layout.json", {"ok": True})
        return {}

    monkeypatch.setattr(batch.flow, "run", fake_run)
    summary = batch.run_series_batch(queue, out_root, asr_workers=2, agy_workers=2, codex_workers=2)
    assert summary == {"total": 2, "ready_submitted": 2, "completed": 1, "skipped_completed": 0, "imported": 0, "failed": 1, "missing_media": 0}
    assert [c[1] for c in calls if c[0] == "a.mp3"] == ["transcribe", "flash", "timing", "speakers", "layout"]
    assert all(c[2:] == ("patch", "agy", "codex") for c in calls)

    status = read_json(out_root / "batch_status.json")
    by_item = {row["item"]: row for row in status["items"]}
    assert by_item["a"]["status"] == "completed"
    assert by_item["b"]["status"] == "failed"

    # Re-running skips completed 'a' and only retries 'b'
    calls.clear()
    summary2 = batch.run_series_batch(queue, out_root)
    assert summary2["ready_submitted"] == 1
    assert all(c[0] == "b.mp3" for c in calls)


def test_agy_audio_call_retries_once_on_timeout(tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp3"
    clip.write_bytes(b"mp3")
    monkeypatch.setattr("backend.pipeline.agy_subscription_client._resolve_executable", lambda: "/usr/bin/agy")
    monkeypatch.setattr("backend.pipeline.agy_subscription_client.subscription_environment", lambda: {})
    monkeypatch.setattr("time.sleep", lambda *_: None)

    attempts = []

    def fake_run(*args, **kwargs):
        attempts.append(kwargs.get("timeout"))
        if len(attempts) == 1:
            raise subprocess.TimeoutExpired(cmd="agy", timeout=360)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "SUCCESS", "structured_output": {"ok": True}}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    res = audio.agy_audio_call("gemini-4-hydrogen-low", clip, "prompt", {"x": 1}, {"type": "object"})
    assert res["structured_output"] == {"ok": True}
    assert len(attempts) == 2


def test_import_candidate_to_editor_updates_unedited_and_protects_published_and_edited(tmp_path):
    from backend.api.sc_api.transcript_review import ReviewStore
    from backend.pipeline.slide_change_pilot import object_sha

    data_root = tmp_path / "data"
    save_json(data_root / "config" / "config.json", {
        "users": [{"id": "junyang168@gmail.com"}],
        "user_roles": [{"user": "junyang168@gmail.com", "role": "editor"}],
        "role_permissions": [{"role": "editor", "permission": p} for p in ("read_any_item", "write_any_item")],
    })
    save_json(data_root / "config" / "sermon.json", [
        {"item": "s-ready", "status": "ready", "title": "Ready"},
        {"item": "s-edited", "status": "assigned", "title": "Edited"},
        {"item": "s-pub", "status": "published", "title": "Pub"},
    ])
    save_json(data_root / "script_review" / "s-ready.json", [{"index": "1", "text": "舊草稿", "type": "content"}])
    save_json(data_root / "transcript_review" / "s-ready" / "context.json", {"revision": 1, "reviews": {}, "groups": [], "occurrences": {}})
    save_json(data_root / "transcript_review" / "s-edited" / "context.json", {"revision": 2, "reviews": {}, "groups": [], "occurrences": {}})
    save_json(data_root / "script_review" / "s-edited.json", [{"index": "1", "text": "人工已改", "type": "content"}])

    out_dir = tmp_path / "out"
    layout_val = {"paragraphs": [{"index": 1, "text": "新草稿。", "start": 0.0, "end": 5.0}]}
    save_json(out_dir / "layout.json", {"value": layout_val, "output_sha256": object_sha(layout_val)})

    res = batch.import_candidate_to_editor(data_root, "s-ready", out_dir)
    assert res["imported"] is True
    assert res["paragraphs"] == 1
    assert read_json(data_root / "script_review" / "s-ready.json")[0]["text"] == "新草稿。"
    assert ReviewStore(data_root).document("junyang168@gmail.com", "s-ready")["script"][0]["text"] == "新草稿。"

    assert batch.import_candidate_to_editor(data_root, "s-edited", out_dir) == {"imported": False, "reason": "human_edits_protected"}
    assert read_json(data_root / "script_review" / "s-edited.json")[0]["text"] == "人工已改"
    assert batch.import_candidate_to_editor(data_root, "s-pub", out_dir) == {"imported": False, "reason": "published_protected"}


def test_transcribe_bisects_incomplete_chunk(tmp_path, monkeypatch):
    media = tmp_path / "m.mp3"
    media.write_bytes(b"audio")
    out = tmp_path / "out"
    out.mkdir()

    monkeypatch.setattr(subprocess, "check_output", lambda *_, **__: b"90.0\n")
    monkeypatch.setattr(audio, "extract", lambda src, dst, *_: dst.write_bytes(b"mp3"))
    calls = []

    def fake_saved_call(folder, request, *_args, **_kwargs):
        calls.append((request["start"], request["end"]))
        if request["end"] - request["start"] > 60:
            return {"model": "gemini-3.5-transcribe", "status": "incomplete"}
        return {
            "model": "gemini-3.5-transcribe",
            "status": "completed",
            "steps": [{"content": [{"annotations": [
                {"type": "word_info", "text": "主", "start_offset": "5.0s", "end_offset": "6.0s", "speaker": "0"}
            ]}]}],
        }

    monkeypatch.setattr("backend.pipeline.media_model_calls.saved_call", fake_saved_call)
    res = audio.transcribe(media, out)
    assert calls == [(0, 90.0), (0, 45.0), (45.0, 90.0)]
    assert len(res["words"]) == 2


