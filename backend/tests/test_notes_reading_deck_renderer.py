"""Unit tests for notes_reading_deck_renderer and notes_scripture_study (#999)."""
from __future__ import annotations

import json
from pathlib import Path

from backend.pipeline.notes_reading_deck_renderer import (
    build_notes_argument_brief,
    build_reading_deck_api_payload,
    render_notes_reading_deck_html,
    validate_notes_reading_deck,
)
from backend.pipeline.notes_scripture_study import (
    build_notes_chapter_study,
    parse_chapter_verse_range,
)


def _make_mock_series(tmp_path: Path) -> Path:
    series_dir = tmp_path / "notes-matthew-01"
    (series_dir / "units" / "U01").mkdir(parents=True)
    (series_dir / "reading_deck").mkdir(parents=True)

    (series_dir / "notes-source.json").write_text(
        json.dumps(
            {
                "project_id": "1章-_耶穌的來歷",
                "title": "第 1 章 耶穌的來歷",
                "source_url": "https://dallas-hlc.org/example",
                "blocks": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (series_dir / "segmentation.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "unit_id": "U01",
                        "title": "1:1-17 耶穌的來歷",
                        "start_sentence_id": "B001#001",
                        "end_sentence_id": "B002#001",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (series_dir / "units" / "U01" / "unit-argument.json").write_text(
        json.dumps(
            {
                "sentences": [
                    {
                        "paragraph": "B001",
                        "block_kind": "prose",
                        "section_category": "釋經",
                        "heading_path": ["1:1-17 耶穌的來歷", "釋經"],
                        "text": "太 1:1 以「來歷之書」展開全卷福音書。",
                    },
                    {
                        "paragraph": "B002",
                        "block_kind": "prose",
                        "section_category": "神學意義",
                        "heading_path": ["1:1-17 耶穌的來歷", "神學意義"],
                        "text": "耶穌是大衛的兒子與亞伯拉罕的後裔。",
                    },
                ],
                "nodes": {
                    "C001": {
                        "kind": "claim",
                        "section_category": "釋經",
                        "statement": "太 1:1 的來歷之書統攝家譜與降生敘事。",
                        "at": [1],
                    },
                    "C002": {
                        "kind": "claim",
                        "section_category": "神學意義",
                        "statement": "耶穌同時承接大衛之約與亞伯拉罕之約。",
                        "at": [2],
                    },
                },
                "edges": [
                    {"from_id": "C001", "to_id": "C002", "relation": "supports", "reason": "標題開門見山"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    deck = {
        "deck_title": "耶穌的來歷：家譜與降生",
        "subtitle": "馬太福音第 1 章圖文精讀",
        "passage": "太 1",
        "slides": [
            {
                "slide_id": "S01",
                "source_unit_id": "U01",
                "source_node_ids": ["C001", "C002"],
                "tag": "太 1:1–17",
                "title": "從「來歷之書」讀懂馬太的開場",
                "banner": "太 1:1 呼應創世記的敘事框架。",
                "layout": "two_column",
                "table_headers": [],
                "table_rows": [],
                "columns": [
                    {
                        "heading": "釋經觀察",
                        "bullets": ["「來歷之書」統攝家譜與降生敘事。"],
                        "highlight": False,
                        "footnote": "",
                    },
                    {
                        "heading": "神學指向",
                        "bullets": ["耶穌承接大衛之約與亞伯拉罕之約。"],
                        "highlight": True,
                        "footnote": "",
                    },
                ],
                "cards": [],
                "stages": [],
                "callout": "馬太開場即將耶穌置於舊約聖約與救贖歷史之中。",
                "reading_notes": ["太 1:1 的標題開門見山交代了耶穌的身世與盟約脈絡。"],
            }
        ],
    }
    (series_dir / "reading_deck" / "reading_deck.json").write_text(
        json.dumps(deck, ensure_ascii=False), encoding="utf-8"
    )
    return series_dir


def test_reading_deck_validation_and_api_payload_zero_jargon(tmp_path: Path) -> None:
    series_dir = _make_mock_series(tmp_path)
    brief = build_notes_argument_brief(series_dir)
    deck = json.loads((series_dir / "reading_deck" / "reading_deck.json").read_text(encoding="utf-8"))

    val = validate_notes_reading_deck(deck, brief)
    assert val["passed"] is True
    assert val["core_claim_coverage_pct"] == 100.0
    assert val["invalid_refs"] == []

    payload = build_reading_deck_api_payload(series_dir)
    assert payload["series"] == "notes-matthew-01"
    assert len(payload["sections"]) == 1
    assert len(payload["slides"]) == 1
    slide = payload["slides"][0]
    assert slide["section_title"] == "1:1-17 耶穌的來歷"
    assert len(slide["excerpts"]) == 2
    # Ensure no internal block_id or unit_id leaked into public slide/section titles
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "B001" not in serialized
    assert "U01" not in serialized
    assert "母本" not in serialized

    html_doc = render_notes_reading_deck_html(deck, brief)
    assert "釋經筆記" in html_doc
    assert "stage-pager" in html_doc
    assert "母本" not in html_doc


def test_notes_scripture_study_builder(tmp_path: Path) -> None:
    series_dir = _make_mock_series(tmp_path)
    cuv_path = tmp_path / "1.json"
    cuv_path.write_text(
        json.dumps({str(i): f"第 {i} 節經文" for i in range(1, 26)}, ensure_ascii=False),
        encoding="utf-8",
    )

    assert parse_chapter_verse_range("太 1:1-17 家譜", chapter=1, max_verse=25) == (1, 17)
    assert parse_chapter_verse_range("3:13–17 受洗", chapter=3, max_verse=17, allow_bare=True) == (13, 17)
    assert parse_chapter_verse_range("解經方法①｜林後 4:4", chapter=4, max_verse=25, allow_bare=True) is None
    assert parse_chapter_verse_range("2:1", chapter=1, max_verse=25, allow_bare=True) is None

    chapter_json, unit_json = build_notes_chapter_study(
        series_dir=series_dir,
        book_code="MAT",
        book_slug="matthew",
        chapter=1,
        cuv_chapter_path=cuv_path,
    )
    assert chapter_json["book"] == "MAT"
    assert chapter_json["chapter"] == 1
    assert chapter_json["units"] == ["N01"]
    assert len(unit_json["entries"]) == 1
    entry = unit_json["entries"][0]
    assert entry["verses"] == [1, 17]
    assert entry["reading_deck"] == {
        "series": "notes-matthew-01",
        "slide": 1,
        "slide_count": 1,
    }


def test_reading_deck_pptx_export_all_layouts(tmp_path: Path) -> None:
    import io
    from pptx import Presentation
    from backend.pipeline.notes_reading_deck_pptx import build_reading_deck_pptx_bytes

    payload = {
        "series": "notes-matthew-01",
        "deck_title": "耶穌的來歷：家譜與降生",
        "subtitle": "馬太福音第 1 章圖文精讀",
        "passage": "太 1",
        "source_url": "https://dallas-hlc.org/example",
        "sections": [
            {"title": "一、開篇結構", "first_slide_index": 0, "slide_count": 4, "slides": []}
        ],
        "slides": [
            {
                "index": 0,
                "section_index": 0,
                "section_title": "一、開篇結構",
                "section_slide_index": 1,
                "section_slide_count": 4,
                "title": "對照表測試",
                "banner": "重點 **醒目** 標示",
                "layout": "comparison_table",
                "table_headers": ["結構", "創世記", "馬太福音"],
                "table_rows": [["標題", "創 5:1", "太 1:1"]],
                "columns": [],
                "cards": [],
                "stages": [],
                "callout": "核心結論一句話。",
                "reading_notes": ["這是第一段 **精讀導言**。"],
                "excerpts": [],
            },
            {
                "index": 1,
                "section_index": 0,
                "section_title": "一、開篇結構",
                "section_slide_index": 2,
                "section_slide_count": 4,
                "title": "三張卡片測試",
                "banner": "",
                "layout": "three_cards",
                "table_headers": [],
                "table_rows": [],
                "columns": [],
                "cards": [
                    {"heading": "卡片一", "body": "說明一"},
                    {"heading": "卡片二", "body": "說明二"},
                    {"heading": "卡片三", "body": "說明三"},
                ],
                "stages": [],
                "callout": "",
                "reading_notes": [],
                "excerpts": [],
            },
            {
                "index": 2,
                "section_index": 0,
                "section_title": "一、開篇結構",
                "section_slide_index": 3,
                "section_slide_count": 4,
                "title": "四階段流程測試",
                "banner": "",
                "layout": "four_stage_flow",
                "table_headers": [],
                "table_rows": [],
                "columns": [],
                "cards": [],
                "stages": [
                    {"label": "① 起點", "lines": ["第一行"], "accent": False},
                    {"label": "② 高峰", "lines": ["第二行"], "accent": True},
                ],
                "callout": "階段結論。",
                "reading_notes": [],
                "excerpts": [],
            },
            {
                "index": 3,
                "section_index": 0,
                "section_title": "一、開篇結構",
                "section_slide_index": 4,
                "section_slide_count": 4,
                "title": "雙欄對照測試",
                "banner": "",
                "layout": "two_column",
                "table_headers": [],
                "table_rows": [],
                "columns": [
                    {"heading": "左欄", "bullets": ["重點 A"], "highlight": False, "footnote": "註解 A"},
                    {"heading": "右欄", "bullets": ["重點 B"], "highlight": True, "footnote": ""},
                ],
                "cards": [],
                "stages": [],
                "callout": "",
                "reading_notes": [],
                "excerpts": [],
            },
        ],
    }

    raw = build_reading_deck_pptx_bytes(payload)
    assert raw[:2] == b"PK"  # valid zip/pptx
    prs = Presentation(io.BytesIO(raw))
    assert len(prs.slides) == 5  # 1 cover + 4 content slides
    # Verify Speaker Notes carry 精讀導言 with markdown stripped
    notes_text = prs.slides[1].notes_slide.notes_text_frame.text
    assert "精讀導言" in notes_text
    assert "**" not in notes_text
    # Verify native PowerPoint table exists on slide 1 (index 1 after cover)
    assert any(sh.has_table for sh in prs.slides[1].shapes)

