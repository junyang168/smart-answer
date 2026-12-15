import json
from pathlib import Path

from backend.pipeline import argument_fidelity as fidelity
from backend.pipeline import argument_roundtrip_verify as roundtrip
from backend.pipeline import notes_argument_runner as R
from backend.pipeline import notes_source as N


def test_segment_and_extract_notes_unit_preserves_heading_and_fidelity_contract(tmp_path: Path):
    proj = tmp_path / "1章-_耶穌的來歷"
    proj.mkdir()
    (proj / "meta.json").write_text(
        json.dumps(
            {
                "id": "1章-_耶穌的來歷",
                "series_id": N.MATTHEW_NOTES_SERIES_ID,
                "project_type": "sermon_note",
                "bible_verse": "太 1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (proj / "final.md").write_text(
        """## 一、太 1:1–4:16 大綱結構與創世記平行

### 釋經

馬太開篇刻意採用創世記「βίβλος γενέσεως」的四段式框架。這樣的結構對應確立了耶穌的來歷。

```
1. 標題
2. 家譜
3. 故事
```

### 生活應用

讀經要看見作者的結構安排。王教授講了一個生活見證故事。
""",
        encoding="utf-8",
    )

    pkg = N.build_notes_source_package(proj)
    units = R.segment_notes_units(pkg)
    assert len(units) == 1
    assert units[0]["unit_id"] == "U01"
    assert units[0]["first_block"] == "B001"
    assert units[0]["last_block"] == "B003"
    assert units[0]["categories"] == ["釋經", "生活應用"]

    class FakeGPT:
        def generate_json(self, system_prompt, user_prompt, json_schema):
            assert "NOTES_RULES" in system_prompt
            payload = json.loads(user_prompt)
            assert payload["unit_id"] == "U01"
            assert any(r["block_kind"] == "outline_block" for r in payload["sentences"])
            return {
                "nodes": [
                    {
                        "id": "C001",
                        "kind": "claim",
                        "statement": "馬太開篇採用創世記 βίβλος γενέσεως 的四段式框架，確立耶穌的來歷。",
                        "at": [1, 2],
                    },
                    {
                        "id": "N1",
                        "kind": "evidence",
                        "statement": "四段式結構大綱（標題、家譜、故事）對應創世記框架。",
                        "at": [3],
                    },
                ],
                "edges": [
                    {
                        "from_id": "N1",
                        "to_id": "C001",
                        "relation": "supports",
                        "reason": "結構大綱支撐框架對應",
                        "at": [3],
                        "attribution": "explicit",
                    }
                ],
                "question_states": [],
                "gaps": [],
            }

    cand = R.extract_notes_unit(pkg, units[0], FakeGPT())
    assert cand["source_type"] == "notes_manuscript"
    assert cand["has_audio"] is False
    assert cand["sources"][0]["source_url"] == f"/resources/notes_to_manuscript_series/{N.MATTHEW_NOTES_SERIES_ID}/1章-_耶穌的來歷"
    assert cand["nodes"]["C001"]["section_category"] == "釋經"
    assert cand["nodes"]["C001"]["block_ids"] == ["B001"]
    assert cand["nodes"]["N1"]["block_ids"] == ["B002"]
    assert cand["sentences"][0]["time"] == ""

    # Verify compatibility with downstream Fidelity and Round-trip extractors
    fid_rows = fidelity.records(cand)
    assert len(fid_rows) == 2
    rt_text = roundtrip.extract_transcript_text(cand)
    assert "βίβλος γενέσεως" in rt_text
    assert "1. 標題" in rt_text


def test_default_notes_out_dir_and_prompt_guardrails(tmp_path: Path):
    out = R.default_notes_out_dir("notes-matthew-01", data_base_dir=tmp_path)
    assert out == tmp_path / "unit_argument_series" / "notes-matthew-01"
    assert "釋經 → 神學意義 跨小節匯聚" in R.NOTES_EXTRACT_PROMPT
    assert "須保留關鍵史實、承重前提、反駁對象與推論橋梁" in R.NOTES_EXTRACT_PROMPT
    assert "由教授的反駁主張 from_id 以 refutes 連向被反駁立場 to_id" in R.NOTES_EXTRACT_PROMPT
    assert "不要為其單獨建立論證節點" in R.NOTES_EXTRACT_PROMPT
    assert "須保留中間橋梁並確保因果方向不倒置" in R.NOTES_EXTRACT_PROMPT
    assert "正反對照實例" in R.NOTES_EXTRACT_PROMPT
    assert "具取信作用的學者背景條件" in R.NOTES_EXTRACT_PROMPT


def test_extract_notes_unit_retries_on_schema_validation_errors(tmp_path: Path):
    proj = tmp_path / "test_proj"
    proj.mkdir()
    (proj / "meta.json").write_text(
        json.dumps({"id": "test_proj", "series_id": N.MATTHEW_NOTES_SERIES_ID, "project_type": "sermon_note"}),
        encoding="utf-8",
    )
    (proj / "final.md").write_text(
        "## 一、測試單元\n\n### 釋經\n\n為何基督必須受苦？因為舊約如此預言。\n",
        encoding="utf-8",
    )
    pkg = N.build_notes_source_package(proj)
    units = R.segment_notes_units(pkg)

    calls: list[dict] = []

    class RetryingGPT:
        def generate_json(self, system_prompt, user_prompt, json_schema):
            payload = json.loads(user_prompt)
            calls.append(payload)
            if len(calls) == 1:
                # Bad attempt 1: answers points to claim instead of question, and question_states omits Q1.
                return {
                    "nodes": [
                        {"id": "Q1", "kind": "question", "statement": "為何基督必須受苦？", "at": [1]},
                        {"id": "C001", "kind": "claim", "statement": "因為舊約如此預言。", "at": [1]},
                    ],
                    "edges": [
                        {"from_id": "Q1", "to_id": "C001", "relation": "answers", "reason": "wrong dir", "at": [1], "attribution": "explicit"},
                    ],
                    "question_states": [],
                    "gaps": [],
                }
            # Good attempt 2: fixes direction and adds Q1 to question_states.
            assert "previous_validation_error" in payload
            assert "an answer must point to a question" in payload["previous_validation_error"]
            return {
                "nodes": [
                    {"id": "Q1", "kind": "question", "statement": "為何基督必須受苦？", "at": [1]},
                    {"id": "C001", "kind": "claim", "statement": "因為舊約如此預言。", "at": [1]},
                ],
                "edges": [
                    {"from_id": "C001", "to_id": "Q1", "relation": "answers", "reason": "直接回答", "at": [1], "attribution": "explicit"},
                ],
                "question_states": [{"question_id": "Q1", "state": "answered", "remaining": ""}],
                "gaps": [],
            }

    cand = R.extract_notes_unit(pkg, units[0], RetryingGPT())
    assert len(calls) == 2
    assert cand["edges"][0]["from_id"] == "C001"
    assert cand["edges"][0]["to_id"] == "Q1"
    assert cand["question_states"] == [{"question_id": "Q1", "state": "answered", "remaining": ""}]


def test_maybe_auto_enqueue_slides_skips_notes_manuscript(tmp_path: Path):
    from backend.pipeline import series_unit_pipeline as sup

    series_dir = tmp_path / "unit_argument_series" / "notes-matthew-test"
    series_dir.mkdir(parents=True)
    (series_dir / "segmentation.json").write_text(
        json.dumps({"source_type": "notes_manuscript", "units": []}),
        encoding="utf-8",
    )
    res = sup.maybe_auto_enqueue_slides("notes-matthew-test", data_base_dir=tmp_path)
    assert res is not None
    assert res["status"] == "skipped"
    assert "reading_deck" in res["detail"]


def test_safe_slides_status_reports_published_for_notes_reading_deck(tmp_path: Path):
    from backend.pipeline import series_unit_reader as reader

    series_dir = tmp_path / "unit_argument_series" / "notes-matthew-test"
    (series_dir / "reading_deck").mkdir(parents=True)
    (series_dir / "segmentation.json").write_text(
        json.dumps({"source_type": "notes_manuscript", "units": [{"unit_id": "U01"}, {"unit_id": "U02"}]}),
        encoding="utf-8",
    )
    (series_dir / "reading_deck" / "reading_deck.json").write_text(
        json.dumps({"slides": [{"source_unit_id": "U01"}, {"source_unit_id": "U01"}, {"source_unit_id": "U02"}]}),
        encoding="utf-8",
    )
    sp = reader._safe_slides_status(tmp_path, "notes-matthew-test")
    assert sp is not None
    assert sp["status"] == "published"
    assert sp["published_count"] == 2
    assert sp["unit_count"] == 2
    assert sp["reading_deck"] is True
    assert sp["slide_count"] == 3


