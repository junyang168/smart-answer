"""Tests for #950: professor slide PNG structural diagrams and Markdown notes."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.api import original_audio
from backend.pipeline import chapter_listening_eval, chapter_slide_diagram_timing, chapter_slides


def _minimal_png() -> bytes:
    # Minimal valid PNG header + IHDR chunk (enough for magic-byte + SHA verification).
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 1600, 960, 8, 6, 0, 0, 0) + b"\x00\x00\x00\x00"


def test_is_renderable_diagram_accepts_png_and_svg_only():
    assert chapter_slides.is_renderable_diagram({"svg": "<svg/>", "sha256": "a" * 64})
    assert chapter_slides.is_renderable_diagram({
        "media_type": "image/png",
        "image_url": f"/api/public/original-audio/diagrams/{'a' * 64}.png",
        "sha256": "a" * 64,
    })
    assert not chapter_slides.is_renderable_diagram({"media_type": "image/png", "sha256": "a" * 64})
    assert not chapter_slides.is_renderable_diagram({"media_type": "image/jpeg", "image_url": "/x.jpg", "sha256": "a" * 64})


def test_timed_diagrams_emits_png_metadata_and_keeps_legacy_svg():
    png_sha = "b" * 64
    svg_sha = "c" * 64
    lines = [
        {"id": "S0001", "start": 10.0, "end": 15.0, "text": "第一句"},
        {"id": "S0002", "start": 20.0, "end": 25.0, "text": "第二句"},
    ]
    slides = [
        {"first": "S0001", "last": "S0001", "title": "PNG 張", "points": [{"sentence": "S0001", "text": "點一", "source": "C1"}], "diagram_ref": png_sha},
        {"first": "S0002", "last": "S0002", "title": "SVG 張", "points": [{"sentence": "S0002", "text": "點二", "source": "C2"}], "diagram_ref": svg_sha},
    ]
    context = {
        "claims": [
            {
                "claim_id": "C1",
                "stated": "S0001",
                "diagrams": [{
                    "sha256": png_sha,
                    "title": "交錯結構",
                    "origin": "professor_slide",
                    "kind": "chiasm",
                    "media_type": "image/png",
                    "image_url": f"/api/public/original-audio/diagrams/{png_sha}.png",
                    "width": 1600,
                    "height": 960,
                    "alt": "A-B-B'-A'",
                }],
            },
            {
                "claim_id": "C2",
                "stated": "S0002",
                "diagrams": [{
                    "sha256": svg_sha,
                    "title": "舊圖",
                    "origin": "professor_diagram",
                    "kind": "comparison",
                    "svg": "<svg/>",
                }],
            },
        ],
    }
    timings = {
        "S0001": {"sha256": png_sha, "sentence": "S0001"},
        "S0002": {"sha256": svg_sha, "sentence": "S0002"},
    }
    placed = chapter_slides.timed_diagrams(slides, lines, context, timings)
    assert placed["S0001"]["media_type"] == "image/png"
    assert placed["S0001"]["image_src"] == f"/api/public/original-audio/diagrams/{png_sha}.png"
    assert placed["S0001"]["width"] == 1600
    assert placed["S0001"]["height"] == 960
    assert placed["S0001"]["alt"] == "A-B-B'-A'"
    assert placed["S0002"]["image_src"].startswith("data:image/svg+xml;base64,")
    assert "media_type" not in placed["S0002"]


def test_user_prompt_includes_professor_slide_notes_markdown():
    decisions = {
        "lecture": "2021 NYSC 測試",
        "passage": "mat-23",
        "pieces": [{"id": "U001", "start": 0.0, "end": 5.0, "text": "測試句。", "sentences": [{"start": 0.0, "end": 5.0, "text": "測試句。"}]}],
        "decisions": [{"id": "U001", "keep": True, "verses": ["mat-23-2-4"], "kind": "釋經"}],
    }
    claim_context = {
        "schema_version": "chapter-slide-outline-context.v1",
        "scope": "subunit",
        "claims": [],
        "professor_slide_notes": [
            {"title": "太23:2–4 希臘文", "markdown": "- `ἐκάθισαν`（記述式、過去時式）"},
        ],
    }
    prompt = chapter_slides.user_prompt("2021 NYSC 測試", decisions, claim_context=claim_context)
    assert "教授投影片參考素材" in prompt
    assert "ἐκάθισαν" in prompt


def test_diagram_timing_questions_accepts_png_labels_without_svg():
    diagram = {
        "title": "交錯結構",
        "media_type": "image/png",
        "image_url": f"/api/public/original-audio/diagrams/{'d' * 64}.png",
        "labels": ["A 諷刺", "B' 真話"],
    }
    state, questions = chapter_slide_diagram_timing._questions(diagram, {"S0001": "第一句"})
    assert state["圖中文字"] == ["A 諷刺", "B' 真話"]
    assert "S0001" in questions


def test_diagram_index_problems_validates_png_file_and_sha(tmp_path: Path):
    raw = _minimal_png()
    sha = hashlib.sha256(raw).hexdigest()
    diag_dir = tmp_path / "slide_diagrams"
    diag_dir.mkdir()
    (diag_dir / f"{sha}.png").write_bytes(raw)

    def _index(image_src: str, diag_sha: str):
        return {
            "sections": [{
                "sermons": [{
                    "stretches": [{"start": 0.0, "end": 60.0}],
                    "transcript": [{"at": 10.0, "text": "句一"}],
                    "slides": [{
                        "title": "結構圖張",
                        "at": 5.0,
                        "seconds": 30.0,
                        "diagram": {
                            "at": 10.0,
                            "title": "交錯結構",
                            "sha256": diag_sha,
                            "media_type": "image/png",
                            "image_src": image_src,
                        },
                    }],
                }],
            }],
        }

    ok = _index(f"/api/public/original-audio/diagrams/{sha}.png", sha)
    assert chapter_listening_eval.diagram_index_problems(ok, data_root=tmp_path) == []

    bad_url = _index("/evil/path.png", sha)
    assert any("invalid" in p for p in chapter_listening_eval.diagram_index_problems(bad_url, data_root=tmp_path))

    # Corrupt file bytes -> invalid PNG header
    (diag_dir / f"{sha}.png").write_bytes(b"not a png")
    assert any("PNG header" in p for p in chapter_listening_eval.diagram_index_problems(ok, data_root=tmp_path))

    # Valid PNG header but wrong content -> sha mismatch
    (diag_dir / f"{sha}.png").write_bytes(raw + b"extra")
    assert any("sha256 mismatch" in p for p in chapter_listening_eval.diagram_index_problems(ok, data_root=tmp_path))

    # Missing file
    (diag_dir / f"{sha}.png").unlink()
    assert any("missing" in p for p in chapter_listening_eval.diagram_index_problems(ok, data_root=tmp_path))


def test_original_audio_slide_diagram_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(original_audio, "DATA_BASE_PATH", tmp_path)
    raw = _minimal_png()
    sha = hashlib.sha256(raw).hexdigest()
    diag_dir = tmp_path / "slide_diagrams"
    diag_dir.mkdir()
    (diag_dir / f"{sha}.png").write_bytes(raw)

    resp = original_audio.slide_diagram(f"{sha}.png")
    assert resp.media_type == "image/png"
    assert "immutable" in resp.headers["cache-control"]

    for bad in ("../etc/passwd", "not-a-sha.png", f"{sha}.svg", f"{'f' * 64}.png"):
        with pytest.raises(HTTPException) as exc:
            original_audio.slide_diagram(bad)
        assert exc.value.status_code == 404
