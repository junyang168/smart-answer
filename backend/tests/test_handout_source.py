import json
from pathlib import Path

import pytest

from backend.pipeline import handout_source as H


def test_parse_handout_strips_headers_joins_cross_page_and_separates_margin_notes():
    md = """# 測試講義

<!-- Page: hebrews_main/handouts/p0027-aaa.jpeg -->

希伯來書　　　王守仁　　　27

**來 3:12-13**
弟兄們、你們要謹慎、把永生神離棄了．

<!-- Page: hebrews_main/handouts/p0028-bbb.jpeg -->

希伯來書　　　王守仁　　　28

---

總要趁著還有今日、天天彼此相勸 (παρακαλεῖτε ἑαυτοὺς not ἀλλήλους 勸別人就是勸自己) 。

| v.16a | 詩 95:7-8 |
| :--- | :--- |
| v.17a | 詩 95:10 |

<!-- Page: hebrews_main/handouts/p0029-ccc.jpeg -->

> **【頁首/頁邊筆記整合】**
> * **創世 3:22-24** ➡️ 不自己決定善惡，尊主為大。

**來 4:1-11 的邏輯：**
* **4:1** 我們有進入安息的應許
* **4:3a** 我們有信心現在進入那安息 ➡️ *[補充：現在沒有真實嘗到安息，只是一部份的祝福]*

[頁邊筆記修正：~~Jos~~ 書 22]
"""
    parsed = H.parse_handout_markdown(md)
    assert [p["page_num"] for p in parsed["pages"]] == [27, 28, 29]
    assert len(parsed["editorial_notes"]) == 1
    assert "書 22" in parsed["editorial_notes"][0]["note"]

    blocks = parsed["blocks"]
    # No printed page header leaked into blocks
    assert all("王守仁" not in b["text"] for b in blocks)

    # First block joined across p.27 -> p.28 and extracted parenthetical Greek exegetical note
    assert blocks[0]["pages"] == [27, 28]
    assert "天天彼此相勸" in blocks[0]["text"]
    assert any(n["kind"] == "parenthetical_exegetical" for n in blocks[0].get("inline_notes", []))

    # Second block is atomic table
    assert blocks[1]["block_kind"] == "table" and blocks[1]["pages"] == [28]

    # Third block is separated handwritten margin note
    assert blocks[2]["block_kind"] == "margin_note" and blocks[2]["layer"] == "margin_note"

    # Fourth block is atomic logic_outline with inline margin supplement extracted
    assert blocks[3]["block_kind"] == "logic_outline"
    assert any(
        n["kind"] == "margin_supplement" and "尚未" not in n["text"] and "一部份的祝福" in n["text"]
        for n in blocks[3].get("inline_notes", [])
    )


def test_build_handout_source_package_rejects_transcript_view(tmp_path: Path):
    proj = tmp_path / "view_proj"
    proj.mkdir()
    (proj / "meta.json").write_text(json.dumps({"id": "view_proj", "project_type": "transcript"}), encoding="utf-8")
    (proj / "unified_source.md").write_text("# test\n", encoding="utf-8")
    with pytest.raises(ValueError, match="transcript editorial view"):
        H.build_handout_source_package(proj)
