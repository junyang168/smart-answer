"""Regression test for Synoptic Gospel active-passage tie-breaking in scripture timing."""

from __future__ import annotations

from backend.pipeline import chapter_slide_scripture_timing


def test_synoptic_parallel_clause_stays_on_active_gospel():
    raw = [{
        "first": "S0001",
        "title": "三卷比較",
        "scriptures": [
            {"ref": "可12:2-6"},
            {"ref": "路20:10-15"},
        ],
    }]
    lines = [
        {"id": "S0001", "start": 0.0, "end": 5.0, "text": "馬可十二章二節：到了時候，打發一個僕人到園戶那裡。"},
        {"id": "S0002", "start": 5.0, "end": 10.0, "text": "路加二十章十節：到了時候，打發一個僕人到園戶那裡去，叫他們把園中當納的果子交給他。"},
        {"id": "S0003", "start": 10.0, "end": 15.0, "text": "園戶竟打了他，叫他空手回去。"},
    ]
    placed, problems = chapter_slide_scripture_timing.locate_readings(
        raw, lines, [], lambda st, q: {k: "other" for k in q}, unplaced=[],
    )
    assert problems == []
    by_sid = {row["sentence"]: row["slug"] for row in placed}
    assert by_sid.get("S0002") == "luk-20-10-15"
    assert by_sid.get("S0003") != "mrk-12-2-6"
