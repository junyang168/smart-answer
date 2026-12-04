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


def test_gold_key_diagrams_carry_across_cuts_and_pass_eval(tmp_path: Path):
    """Gold Key regression for 2021/U01 Slide 2 (Chiasm) and Slide 3 (Seven Woes).

    When a slide with a structural diagram is split across short audio stretches,
    the diagram must remain attached to every subsequent slice of that slide
    (just like revealed points and scriptures), never vanishing after the first slice.
    """
    from backend.pipeline import chapter_listening_cuts

    raw = _minimal_png()
    sha = hashlib.sha256(raw).hexdigest()
    diag_dir = tmp_path / "slide_diagrams"
    diag_dir.mkdir()
    (diag_dir / f"{sha}.png").write_bytes(raw)

    # Gold Key 2: Slide 3 (406.04..576.0) split across multiple cuts after diagram.at=408.0
    row = {
        "stretches": [{"start": 406.04, "end": 576.0}],
        "slides": [{
            "at": 406.04,
            "seconds": 169.96,
            "title": "七禍的交叉結構與重點",
            "points": [{"at": 440.0, "text": "七段按A、B、C、D，再返回C′、B′、A′，彼此相連。"}],
            "scriptures": [],
            "verses": ["mat-23-13-32"],
            "diagram": {
                "at": 408.0,
                "title": "太 23:13–32 七禍交錯結構",
                "origin": "professor_slide",
                "kind": "chiasm",
                "sha256": sha,
                "media_type": "image/png",
                "image_src": f"/api/public/original-audio/diagrams/{sha}.png",
            },
        }],
        "transcript": [
            {"at": 408.0, "end": 411.8, "text": "太23:13-32"},
            {"at": 418.13, "end": 420.8, "text": "A. 13不承認耶穌為彌賽亞"},
            {"at": 440.0, "end": 448.0, "text": "七段彼此相連"},
        ],
    }
    edit = {
        "media": "2021-u01.mp3",
        "excluded": [],
        "audio_sha256": "e" * 64,
        "clock": [
            {"start": 406.04, "end": 411.85, "media_start": 319.04},
            {"start": 418.13, "end": 420.81, "media_start": 331.13},
            {"start": 422.75, "end": 576.0, "media_start": 335.75},
        ],
    }
    projected = chapter_listening_cuts._project_row(row, edit)
    assert len(projected["slides"]) == 3
    for sl in projected["slides"]:
        assert sl.get("diagram") is not None, f"Diagram vanished on slice at={sl['at']}"
        assert sl["diagram"]["sha256"] == sha

    # Must also pass diagram_index_problems on all carried-over slices!
    index = {"sections": [{"sermons": [projected]}]}
    assert chapter_listening_eval.diagram_index_problems(index, data_root=tmp_path) == []

    # Conversely, a slice BEFORE diagram.at (like Slide 1 88.0..222.87 before diagram.at=223.18)
    # must NOT show the diagram prematurely.
    row_pre = {
        "stretches": [{"start": 88.0, "end": 340.0}],
        "slides": [{
            "at": 88.0,
            "seconds": 252.0,
            "title": "諷刺與真話並不矛盾",
            "points": [{"at": 198.36, "text": "問題"}],
            "scriptures": [{"at": 166.3, "scripture": "mat-23-1-4", "label": "馬太福音 23:1-4"}],
            "verses": ["mat-23-1-4"],
            "diagram": {
                "at": 223.18,
                "title": "太 23:2–4 諷刺與真話的交錯結構",
                "origin": "professor_slide",
                "kind": "chiasm",
                "sha256": sha,
                "media_type": "image/png",
                "image_src": f"/api/public/original-audio/diagrams/{sha}.png",
            },
        }],
        "transcript": [
            {"at": 166.3, "end": 170.0, "text": "經文"},
            {"at": 223.18, "end": 224.2, "text": "太23:2-4"},
            {"at": 231.32, "end": 240.0, "text": "講解"},
        ],
    }
    edit_pre = {
        "media": "2021-u01.mp3",
        "excluded": [],
        "audio_sha256": "e" * 64,
        "clock": [
            {"start": 88.0, "end": 222.87, "media_start": 1.0},
            {"start": 223.18, "end": 224.26, "media_start": 136.18},
            {"start": 231.32, "end": 340.0, "media_start": 144.32},
        ],
    }
    proj_pre = chapter_listening_cuts._project_row(row_pre, edit_pre)
    assert proj_pre["slides"][0].get("diagram") is None
    assert proj_pre["slides"][1].get("diagram") is not None
    assert proj_pre["slides"][2].get("diagram") is not None

    # Continuity guard: if a subsequent slice of the same slide ever drops its diagram,
    # diagram_index_problems must fail closed and block stage/publish.
    broken = {
        "sections": [{
            "sermons": [{
                **projected,
                "slides": [
                    projected["slides"][0],
                    {k: v for k, v in projected["slides"][1].items() if k != "diagram"},
                    projected["slides"][2],
                ],
            }],
        }],
    }
    broken_problems = chapter_listening_eval.diagram_index_problems(broken, data_root=tmp_path)
    assert any("Diagram disappeared across cut" in p for p in broken_problems)

