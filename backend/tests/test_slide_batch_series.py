from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.pipeline import slide_batch_series as sbs
from backend.pipeline.original_slide_extraction import POLICY as ORIGINAL_PNG_POLICY
from backend.pipeline.slide_change_pilot import file_sha, save_json


def _make_review_item(
    data_root: Path,
    item: str,
    *,
    mime: str = "video/mp4",
    visual_assets: dict | None = None,
    source_video_sha256: str | None = None,
    legacy_filename: str | None = None,
    legacy_size: int | None = None,
) -> Path:
    folder = data_root / "transcript_review" / item
    folder.mkdir(parents=True, exist_ok=True)
    ctx = {
        "media_mime_type": mime,
        "visual_assets": visual_assets or {},
    }
    if source_video_sha256:
        ctx["source_video_sha256"] = source_video_sha256
    save_json(folder / "context.json", ctx)
    if legacy_filename is not None:
        rec = {"legacy_media_filename": legacy_filename}
        if legacy_size is not None:
            rec["legacy_media_size"] = legacy_size
        save_json(folder / "source-record.json", rec)
    return folder


def test_classify_existing_slides():
    assert sbs.classify_existing_slides({}) == "none"
    assert sbs.classify_existing_slides({"visual_assets": {}}) == "none"
    assert (
        sbs.classify_existing_slides(
            {"visual_assets": {"a1": {"image": "x.png", "svg_path": "x.svg"}}}
        )
        == "legacy_slides"
    )
    assert (
        sbs.classify_existing_slides(
            {
                "visual_assets": {
                    "a1": {"source_material": {"policy": ORIGINAL_PNG_POLICY}},
                    "a2": {"source_material": {"policy": ORIGINAL_PNG_POLICY}},
                }
            }
        )
        == "current_png_markdown"
    )


def test_build_manifest_resolution_and_ordering(tmp_path: Path):
    data_root = tmp_path / "data"
    out_root = tmp_path / "out"
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)

    # Create sample video files
    vid_pub = media_dir / "pub.mp4"
    vid_pub.write_bytes(b"published-video-bytes")
    vid_ready = media_dir / "ready.mp4"
    vid_ready.write_bytes(b"ready-video-bytes")
    vid_ruxin = media_dir / "renamed_ruxin.mp4"
    vid_ruxin.write_bytes(b"ruxin-sha-only-video-bytes")
    vid_legacy = media_dir / "legacy.mp4"
    vid_legacy.write_bytes(b"legacy-upgrade-bytes")

    save_json(
        data_root / "config" / "sermon.json",
        [
            {"item": "audio_one", "status": "ready"},
            {"item": "done_current", "status": "published"},
            {"item": "pub_fresh", "status": "published"},
            {"item": "ready_fresh", "status": "ready"},
            {"item": "ruxin_proc", "status": "processing"},
            {"item": "legacy_item", "status": "assigned"},
        ],
    )
    save_json(
        data_root / "config" / "sermon_series.json",
        [{"id": "s1", "title": "Series 1", "sermons": ["pub_fresh", "ready_fresh"]}],
    )

    _make_review_item(data_root, "audio_one", mime="audio/mpeg")
    _make_review_item(
        data_root,
        "done_current",
        mime="video/mp4",
        visual_assets={"a1": {"source_material": {"policy": ORIGINAL_PNG_POLICY}}},
    )
    _make_review_item(
        data_root,
        "pub_fresh",
        mime="video/mp4",
        legacy_filename="pub.mp4",
        legacy_size=vid_pub.stat().st_size,
    )
    _make_review_item(
        data_root,
        "ready_fresh",
        mime="video/mp4",
        legacy_filename="ready.mp4",
    )
    _make_review_item(
        data_root,
        "ruxin_proc",
        mime="video/mp4",
        source_video_sha256=file_sha(vid_ruxin),
    )
    _make_review_item(
        data_root,
        "legacy_item",
        mime="video/mp4",
        visual_assets={"a1": {"image": "old.png"}},
        legacy_filename="legacy.mp4",
    )

    manifest = sbs.build_manifest(
        data_root=data_root,
        out_root=out_root,
        search_dirs=(media_dir,),
        transcription_manifest=None,
        include_legacy_upgrades=True,
    )
    assert manifest["audio_only_count"] == 1
    assert manifest["skipped_current_count"] == 1
    assert manifest["total_items"] == 4
    assert manifest["resolved_count"] == 4
    assert manifest["unresolved_count"] == 0

    ordered_names = [row["item"] for row in manifest["items"]]
    assert ordered_names == ["pub_fresh", "ready_fresh", "legacy_item", "ruxin_proc"]

    by_item = {row["item"]: row for row in manifest["items"]}
    assert by_item["legacy_item"]["mode"] == "legacy_upgrade"
    assert by_item["pub_fresh"]["mode"] == "fresh"
    assert by_item["ruxin_proc"]["resolved_via"] == "sha256_scan"
    assert by_item["ruxin_proc"]["video_path"] == str(vid_ruxin)


def test_prescan_item_and_summarize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vid = tmp_path / "demo.mp4"
    vid.write_bytes(b"fake-mp4")
    sha = file_sha(vid)
    work_dir = tmp_path / "work" / "editor-slides"

    monkeypatch.setattr(sbs, "probe_duration_seconds", lambda p: 120.5)

    def fake_sample(video, out, *, start_ms, end_ms, include_initial=False):
        assert start_ms == 0
        assert end_ms == 120500
        assert include_initial is True
        return (
            {
                "identity": {"source_sha256": sha},
                "original_width": 1280,
                "original_height": 720,
                "frames": [{"id": "f-0"}, {"id": "f-1"}],
            },
            {
                "candidates": [
                    {"id": "c-initial", "initial_acquisition": True},
                    {"id": "c-0001"},
                    {"id": "c-0002"},
                ]
            },
        )

    monkeypatch.setattr(sbs, "sample_and_detect", fake_sample)
    entry = {
        "item": "demo",
        "slug": "demo-1234",
        "status": "published",
        "mode": "fresh",
        "series_title": "S1",
        "video_path": str(vid),
        "video_sha256": sha,
        "work_dir": str(work_dir),
    }
    res = sbs.prescan_item(entry)
    assert res["prescan_status"] == "done"
    assert res["non_initial_changes"] == 2
    assert res["bucket"] == "1_10_changes"
    assert (work_dir / "prescan-summary.json").is_file()

    summary = sbs.summarize_prescan([res])
    assert summary["done"] == 1
    assert summary["failed"] == 0
    assert summary["buckets"] == {"1_10_changes": 1}
