"""Unit tests for backend.pipeline.handout_lecture_renderer (#986)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.pipeline import handout_lecture_renderer as hlr


def _write_synthetic_handout_run(run_dir: Path) -> None:
    (run_dir / "units" / "U01").mkdir(parents=True)
    (run_dir / "units" / "U02").mkdir(parents=True)

    pkg = {
        "project_id": "test_heb",
        "title": "測試希伯來書講義",
        "pages": [29, 30],
        "blocks": [
            {
                "block_id": "B001",
                "block_kind": "prose",
                "layer": "printed",
                "pages": [29],
                "page_images": ["heb/p29.jpeg"],
                "text": "約書亞時代的安息與末世安息不同，但原則相同。",
            },
            {
                "block_id": "B002",
                "block_kind": "prose",
                "layer": "printed",
                "pages": [30],
                "page_images": ["heb/p30.jpeg"],
                "text": "來 4:12-13 神的道是活潑的。",
            },
        ],
    }
    units = [
        {
            "unit_id": "U01",
            "title": "兩個安息",
            "passage": "來 4:1-11",
            "first_block": "B001",
            "last_block": "B001",
            "block_indices": [0, 0],
            "pages": [29],
            "rationale": "main",
        },
        {
            "unit_id": "U02",
            "title": "接續經文",
            "passage": "來 4:12-13",
            "first_block": "B002",
            "last_block": "B002",
            "block_indices": [1, 1],
            "pages": [30],
            "rationale": "juxtaposition",
        },
    ]
    u01_arg = {
        "nodes": {
            "C001": {
                "kind": "claim",
                "layer": "printed",
                "statement": "約書亞時代的安息（κατάπαυσις）是進迦南地；希伯來書應許的安息（σαββατισμὸς）是末世天上的安息。",
                "pages": [29],
            },
            "C002": {
                "kind": "claim",
                "layer": "printed",
                "statement": "雖然這兩個安息不一樣，但進入安息的原則完全相同：不信就不能進入。",
                "pages": [29],
            },
            "N1": {
                "kind": "evidence",
                "layer": "printed",
                "statement": "來 4:7-9 大衛書上又限定今日。",
                "pages": [29],
            },
            "N2": {
                "kind": "evidence",
                "layer": "printed",
                "statement": "書 21:44 進迦南後就成就了。",
                "pages": [29],
            },
            "N3": {
                "kind": "observation",
                "layer": "margin_note",
                "statement": "現在尚未完全得到安息。",
                "pages": [29],
            },
            "N4": {
                "kind": "observation",
                "layer": "margin_note",
                "statement": "創 3:22-24 頁首獨立筆記。",
                "pages": [29],
            },
        },
        "edges": [
            {"from_id": "N1", "to_id": "C001", "relation": "supports", "reason": "r1"},
            {"from_id": "N2", "to_id": "C001", "relation": "supports", "reason": "r2"},
            {"from_id": "C001", "to_id": "C002", "relation": "contextualizes", "reason": "r3"},
            {"from_id": "N3", "to_id": "C001", "relation": "qualifies", "reason": "margin"},
        ],
        "gaps": [],
    }
    u02_arg = {
        "nodes": {
            "N1": {
                "kind": "evidence",
                "layer": "printed",
                "statement": "來 4:12-13 神的道（λόγος）是活潑的。",
                "pages": [30],
            }
        },
        "edges": [],
        "gaps": [{"description": "原講義僅並列經文未展開講評", "at": [1]}],
    }

    (run_dir / "handout-source.json").write_text(json.dumps(pkg, ensure_ascii=False), encoding="utf-8")
    (run_dir / "segmentation.json").write_text(
        json.dumps({"version": "handout_unit_segmentation_v1", "units": units}, ensure_ascii=False),
        encoding="utf-8",
    )
    (run_dir / "units" / "U01" / "unit-argument.json").write_text(
        json.dumps(u01_arg, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "units" / "U02" / "unit-argument.json").write_text(
        json.dumps(u02_arg, ensure_ascii=False), encoding="utf-8"
    )


def _sample_valid_deck() -> dict[str, Any]:
    return {
        "deck_title": "測試希伯來書講義",
        "subtitle": "進階釋經課",
        "slides": [
            {
                "slide_id": "S01",
                "kind": "lecture",
                "layout": "comparison_table",
                "source_unit_ids": ["U01"],
                "source_node_ids": ["U01:C001", "U01:C002", "U01:N1", "U01:N2", "U01:N3"],
                "pages": [29],
                "tag": "來 4:7-9 · 兩種安息對比",
                "title": "兩種安息的區分與共同原則",
                "banner": "",
                "table_headers": ["項目", "約書亞的安息", "末世安息"],
                "table_rows": [["原文", "κατάπαυσις", "σαββατισμὸς"]],
                "columns": [],
                "cards": [],
                "stages": [],
                "callout": "共同原則：不信就不能進入。",
                "margin_notes": ["【頁邊補充】現在尚未完全得到安息。"],
                "script_paragraphs": [
                    "各位看，這裡有兩種安息（來 4:7-9）。【頁邊補充：現在尚未完全得到安息。】"
                ],
                "standalone_margin_appendix": [],
            },
            {
                "slide_id": "S02",
                "kind": "juxtaposition_only",
                "layout": "juxtaposition_and_progression",
                "source_unit_ids": ["U02"],
                "source_node_ids": ["U02:N1"],
                "pages": [30],
                "tag": "來 4:12-13",
                "title": "並列經文",
                "banner": "",
                "table_headers": [],
                "table_rows": [],
                "columns": [
                    {
                        "heading": "並列經文",
                        "bullets": ["來 4:12-13 神的道（λόγος）是活潑的。"],
                        "highlight": False,
                        "footnote": "",
                    }
                ],
                "cards": [],
                "stages": [],
                "callout": "",
                "margin_notes": [],
                "script_paragraphs": ["原講義本頁僅並列經文，未寫展開講評，故不代為補寫課堂推論。"],
                "standalone_margin_appendix": ["創 3:22-24 頁首獨立筆記。"],
            },
            {
                "slide_id": "S03",
                "kind": "church_discussion",
                "layout": "church_discussion",
                "source_unit_ids": ["U01"],
                "source_node_ids": ["U01:C002"],
                "pages": [29],
                "tag": "生活應用 · 教會查經延伸（非王教授原講義正文）",
                "title": "生活應用討論",
                "banner": "",
                "table_headers": [],
                "table_rows": [],
                "columns": [
                    {
                        "heading": "王教授講義依據",
                        "bullets": ["不信就不能進入。"],
                        "highlight": False,
                        "footnote": "",
                    },
                    {
                        "heading": "小組討論題",
                        "bullets": ["這對我們生活有什麼提醒？"],
                        "highlight": True,
                        "footnote": "",
                    },
                ],
                "cards": [],
                "stages": [],
                "callout": "",
                "margin_notes": [],
                "script_paragraphs": [
                    "【帶領人說明】本頁為教會查經延伸，非王教授原講義正文，不以教授第一人稱口吻代寫。"
                ],
                "standalone_margin_appendix": [],
            },
        ],
    }


def test_build_argument_brief_detects_hubs_contrast_and_boundaries(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    _write_synthetic_handout_run(run_dir)

    brief = hlr.build_argument_brief(run_dir)
    assert brief["project_id"] == "test_heb"
    assert brief["_juxtaposition_unit_ids"] == ["U02"]
    assert len(brief["global_contrast_hubs"]) == 1
    assert brief["global_contrast_hubs"][0]["ref"] == "U01:C001"
    assert len(brief["standalone_margin_notes"]) == 1
    assert brief["standalone_margin_notes"][0]["ref"] == "U01:N4"
    u01 = brief["units"][0]
    assert len(u01["qualifying_margin_notes"]) == 1
    assert u01["qualifying_margin_notes"][0]["qualifies_ref"] == "U01:C001"


def test_validate_lecture_deck_passes_and_catches_violations(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    _write_synthetic_handout_run(run_dir)
    brief = hlr.build_argument_brief(run_dir)

    deck = _sample_valid_deck()
    val = hlr.validate_lecture_deck(deck, brief)
    assert val["ok"] is True
    assert val["claim_coverage_pct"] == 100.0
    assert val["comparison_slides"] == ["S01"]

    # Inject forbidden 3rd-person voice + invalid node ref + missing disclaimer
    bad = json.loads(json.dumps(deck))
    bad["slides"][0]["source_node_ids"].append("U01:C999")
    bad["slides"][0]["script_paragraphs"][0] = "這證明作者想強調安息。"
    bad["slides"][2]["tag"] = "生活應用"
    bad["slides"][2]["script_paragraphs"][0] = "大家討論一下。"
    bad_val = hlr.validate_lecture_deck(bad, brief)
    assert bad_val["ok"] is False
    assert "S01:U01:C999" in bad_val["invalid_node_refs"]
    assert len(bad_val["forbidden_voice_hits"]) == 1
    assert any("church_discussion" in e for e in bad_val["boundary_errors"])


def test_end_to_end_pipeline_with_mock_clients_and_html_render(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    out_dir = tmp_path / "out"
    _write_synthetic_handout_run(run_dir)

    class FakeGPT:
        def generate_json(self, **kwargs: Any) -> dict[str, Any]:
            return _sample_valid_deck()

    class FakeReviewer:
        def generate_json(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "passed": True,
                "hub_coverage_ok": True,
                "summary": "All slides faithful and grounded.",
                "findings": [],
            }

    res = hlr.run_handout_lecture_pipeline(
        run_dir,
        out_dir,
        skip_pdf=True,
        gpt_client=FakeGPT(),
        review_client=FakeReviewer(),
    )
    assert res["validation"]["ok"] is True
    assert res["fidelity"]["passed"] is True
    html_text = Path(res["html_path"]).read_text(encoding="utf-8")
    assert '<span class="greek">κατάπαυσις</span>' in html_text
    assert '<span class="greek">σαββατισμὸς</span>' in html_text
    assert "discussion-card" in html_text
    assert "論證層溯源" not in html_text
    assert "依論證層還原第一人稱口吻" not in html_text
