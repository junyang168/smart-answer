import json
from pathlib import Path

import pytest

from backend.pipeline import notes_source as N


def test_parse_notes_markdown_preserves_heading_tree_and_atomic_blocks():
    md = """# 天國的比喻

馬太福音 13 章釋經

## 一：馬太福音 13 章的結構

本章在結構上呈現前後呼應。前半段向眾人講，後半段向門徒講。

```
1.	向群眾 3b-33
	A	撒種的比喻 3b-9

2.	休止
	A.	比喻應驗預言 34-35
```

---

## 五：καὶ與μήποτε的上下文解讀

### 釋經（Exegesis）

> 提後2:25：「用溫柔勸戒那抵擋的人．μήποτε神給他們悔改的心」

**μήποτε的語氣轉變**

這種區分揭示了恐怕（μήποτε，或者）的兩種可能語氣：
- 「恐怕」= 希望事情不會發生
- 「或者」= 事情有可能發生

| 太 13:10~16 | 可 4:10~12 |
| :--- | :--- |
| 13 **因為**（原因） | 12 **為要**（目的） |

### 附錄（Appendix）

**關於亞蘭文語法影響的說明**

亞蘭文是第一世紀巴勒斯坦地區猶太人的日常用語。
"""
    parsed = N.parse_notes_markdown(md)
    assert parsed["title"] == "天國的比喻"
    assert parsed["subtitle"] == "馬太福音 13 章釋經"
    assert [s["section_id"] for s in parsed["sections"]] == ["S01", "S02"]
    assert parsed["sections"][0]["categories"] == ["釋經"]
    assert parsed["sections"][1]["categories"] == ["釋經", "附錄"]

    blocks = parsed["blocks"]
    kinds = [b["block_kind"] for b in blocks]
    assert kinds == [
        "prose",
        "outline_block",
        "scripture_quote",
        "prose",
        "list_block",
        "table",
        "prose",
    ]

    # Headings and horizontal rules must never be emitted as standalone blocks
    for b in blocks:
        assert not b["text"].startswith("#")
        assert b["text"].strip() != "---"
        assert b["text"].strip() != "馬太福音 13 章釋經"

    # Outline block preserved atomically including blank line and indentation
    outline = blocks[1]
    assert "1.\t向群眾 3b-33" in outline["text"]
    assert "\n\n2.\t休止" in outline["text"]
    assert outline["heading_path"] == ["天國的比喻", "一：馬太福音 13 章的結構"]

    # Bold subheading attached to heading_path, not emitted as a block
    prose_after_bold = blocks[3]
    assert prose_after_bold["heading_path"] == [
        "天國的比喻",
        "五：καὶ與μήποτε的上下文解讀",
        "釋經（Exegesis）",
        "μήποτε的語氣轉變",
    ]
    assert any(n["kind"] == "parenthetical_original" for n in prose_after_bold.get("inline_notes", []))

    # Table preserved atomically
    tbl = blocks[5]
    assert tbl["block_kind"] == "table"
    assert len(tbl["text"].splitlines()) == 3

    # Appendix category normalized
    app = blocks[6]
    assert app["section_category"] == "附錄"
    assert app["heading_path"][-1] == "關於亞蘭文語法影響的說明"

    # Sentence projection splits prose cleanly while keeping atomic blocks as single rows
    sents = N.project_blocks_to_sentences("13_章", blocks)
    prose0_sents = [s for s in sents if s["paragraph"] == "B001"]
    assert len(prose0_sents) == 2
    assert "".join(s["text"] for s in prose0_sents) == blocks[0]["text"]
    outline_sents = [s for s in sents if s["paragraph"] == "B002"]
    assert len(outline_sents) == 1
    assert outline_sents[0]["modality"] == "notes_outline_block"
    assert outline_sents[0]["text"] == outline["text"]


def test_build_notes_source_package_rejects_transcript_views_and_study_series(tmp_path: Path):
    notes_root = tmp_path / "notes_to_surmon"
    notes_root.mkdir()
    series_db = [
        {
            "id": N.MATTHEW_NOTES_SERIES_ID,
            "title": "馬太福音釋經",
            "project_type": "sermon_note",
            "lectures": [
                {
                    "id": "lec1",
                    "title": "L1",
                    "project_ids": ["valid_note", "legacy_no_type", "transcript_view", "symlink_view"],
                }
            ],
        },
        {
            "id": N.MATTHEW_STUDY_TRANSCRIPT_SERIES_ID,
            "title": "馬太福音查經",
            "project_type": "transcript",
            "lectures": [{"id": "lec2", "title": "L2", "project_ids": ["study_proj"]}],
        },
    ]
    (notes_root / "series_db.json").write_text(json.dumps(series_db, ensure_ascii=False), encoding="utf-8")

    # 1. Valid sermon_note
    p1 = notes_root / "valid_note"
    p1.mkdir()
    (p1 / "meta.json").write_text(
        json.dumps({"id": "valid_note", "series_id": N.MATTHEW_NOTES_SERIES_ID, "project_type": "sermon_note"}),
        encoding="utf-8",
    )
    (p1 / "final.md").write_text("## 一、測試\n\n### 釋經\n\n這是有效釋經筆記。\n", encoding="utf-8")

    # 2. Legacy note with omitted project_type (still valid because not transcript)
    p2 = notes_root / "legacy_no_type"
    p2.mkdir()
    (p2 / "meta.json").write_text(
        json.dumps({"id": "legacy_no_type", "series_id": N.MATTHEW_NOTES_SERIES_ID}),
        encoding="utf-8",
    )
    (p2 / "final.md").write_text("## 一、舊版筆記\n\n沒有寫 project_type 的實體筆記。\n", encoding="utf-8")

    # 3. Direct project_type == "transcript"
    p3 = notes_root / "transcript_view"
    p3.mkdir()
    (p3 / "meta.json").write_text(
        json.dumps({"id": "transcript_view", "series_id": N.MATTHEW_NOTES_SERIES_ID, "project_type": "transcript"}),
        encoding="utf-8",
    )
    (p3 / "final.md").write_text("## 一、編輯視圖\n\n不應入庫。\n", encoding="utf-8")

    # 4. Symlink pointing into transcripts_to_manuscript
    t_root = tmp_path / "transcripts_to_manuscript" / "symlink_target"
    t_root.mkdir(parents=True)
    (t_root / "meta.json").write_text(json.dumps({"id": "symlink_target", "project_type": "sermon_note"}), encoding="utf-8")
    (t_root / "final.md").write_text("## 一、連結視圖\n\n不應入庫。\n", encoding="utf-8")
    p4 = notes_root / "symlink_view"
    p4.symlink_to(t_root)

    # 5. Project belonging to 馬太福音查經 series
    p5 = notes_root / "study_proj"
    p5.mkdir()
    (p5 / "meta.json").write_text(
        json.dumps({"id": "study_proj", "series_id": N.MATTHEW_STUDY_TRANSCRIPT_SERIES_ID}),
        encoding="utf-8",
    )
    (p5 / "final.md").write_text("## 一、查經視圖\n\n不應入庫。\n", encoding="utf-8")

    pkg1 = N.build_notes_source_package(p1)
    assert pkg1["schema_version"] == "notes_source_v1"
    assert pkg1["source_type"] == "notes_manuscript"
    assert pkg1["has_audio"] is False
    assert pkg1["project_id"] == "valid_note"
    assert pkg1["source_url"] == f"/resources/notes_to_manuscript_series/{N.MATTHEW_NOTES_SERIES_ID}/valid_note"
    assert len(pkg1["blocks"]) == 1

    pkg2 = N.build_notes_source_package(p2)
    assert pkg2["project_id"] == "legacy_no_type"

    with pytest.raises(ValueError, match="transcript"):
        N.build_notes_source_package(p3)
    with pytest.raises(ValueError, match="transcripts_to_manuscript"):
        N.build_notes_source_package(p4)
    with pytest.raises(ValueError, match="excluded transcript study series"):
        N.build_notes_source_package(p5)

    with pytest.raises(ValueError, match="transcript series"):
        N.discover_notes_projects(notes_root, series_id=N.MATTHEW_STUDY_TRANSCRIPT_SERIES_ID)

    disc = N.discover_notes_projects(notes_root, series_id=N.MATTHEW_NOTES_SERIES_ID)
    assert [x["project_id"] for x in disc["included"]] == ["valid_note", "legacy_no_type"]
    assert [x["project_id"] for x in disc["excluded"]] == ["transcript_view", "symlink_view"]


def test_real_matthew_notes_corpus_isolation_and_chapter_13_structure():
    notes_root = Path("/opt/homebrew/var/www/church/web/data/notes_to_surmon")
    if not (notes_root / "series_db.json").is_file():
        pytest.skip("Real notes_to_surmon corpus not available in this environment")

    # 馬太福音查經 must be refused
    with pytest.raises(ValueError, match="transcript series"):
        N.discover_notes_projects(notes_root, series_id=N.MATTHEW_STUDY_TRANSCRIPT_SERIES_ID)

    disc = N.discover_notes_projects(notes_root, series_id=N.MATTHEW_NOTES_SERIES_ID)
    assert len(disc["included"]) == 20
    assert sorted(x["project_id"] for x in disc["excluded"]) == [
        "16_章_-_榮耀、信心",
        "17_章_登山變像_醫治鬼附之子",
    ]

    # All 20 included projects must parse cleanly
    for item in disc["included"]:
        pkg = N.build_notes_source_package(Path(item["project_dir"]))
        assert pkg["source_type"] == "notes_manuscript"
        assert pkg["has_audio"] is False
        assert pkg["blocks"], f"No blocks parsed for {item['project_id']}"
        assert pkg["sections"], f"No ## sections parsed for {item['project_id']}"

    # Detailed check on 13_章 (Eval Key target)
    pkg13 = N.build_notes_source_package(notes_root / "13_章")
    assert pkg13["doc_title"] == "天國的比喻"
    assert len(pkg13["sections"]) == 10
    assert sum(1 for b in pkg13["blocks"] if b["block_kind"] == "outline_block") == 1
    assert sum(1 for b in pkg13["blocks"] if b["block_kind"] == "table") == 4
    assert all(not b["text"].startswith("#") for b in pkg13["blocks"])

    # Embedded human-curated SVG diagram & deterministic section source_pages check on 3_章
    pkg3 = N.build_notes_source_package(notes_root / "3_章-_施洗約翰，耶穌受洗")
    diagrams = [b for b in pkg3["blocks"] if b["block_kind"] == "diagram"]
    assert len(diagrams) == 1
    assert diagrams[0]["origin"] == "editorial_svg"
    assert diagrams[0]["image_url"].endswith("jesus_remnant_jews_pyramid.svg")
    assert pkg3["sections"][0]["source_pages"] == [
        "notes_main/chapter1-4/13.jpeg",
        "notes_main/chapter1-4/14.jpeg",
        "notes_main/chapter1-4/15.jpeg",
        "notes_main/chapter1-4/16.jpeg",
    ]

