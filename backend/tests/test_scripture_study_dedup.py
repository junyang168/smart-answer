import json
from pathlib import Path

from backend.pipeline import scripture_study_dedup as dedup


def test_grade_dedup_decisions_detects_duplicates_false_merges_and_verse_truncation():
    key = {
        "s/U01": {"action": "merge", "acceptable_targets": {"e1", "e2"}, "expected_verses": (1, 12)},
        "s/U02": {"action": "standalone", "acceptable_targets": set(), "expected_verses": (20, 20)},
    }
    perfect = [
        {"candidate_id": "s/U01", "action": "merge", "target_entry_ids": ["e1", "e2"], "verses": [1, 12], "reason": "ok"},
        {"candidate_id": "s/U02", "action": "standalone", "target_entry_ids": [], "verses": [20, 20], "reason": "ok"},
    ]
    res_ok = dedup.grade_dedup_decisions(perfect, key)
    assert res_ok["passed"] is True
    assert res_ok["duplicate_cards"] == 0
    assert res_ok["false_merges"] == 0
    assert res_ok["verse_range_ok"] == "2/2"

    bad = [
        {"candidate_id": "s/U01", "action": "standalone", "target_entry_ids": [], "verses": [1, 1], "reason": "missed"},
        {"candidate_id": "s/U02", "action": "merge", "target_entry_ids": ["e1"], "verses": [20, 20], "reason": "wrong"},
    ]
    res_bad = dedup.grade_dedup_decisions(bad, key)
    assert res_bad["passed"] is False
    assert res_bad["duplicate_cards"] == 1
    assert res_bad["false_merges"] == 1
    assert res_bad["verse_range_ok"] == "1/2"


def test_match_chapter_entries_sanitizes_unknown_targets_and_bounds():
    class FakeGPT:
        def generate_json(self, system_prompt, user_prompt, json_schema):
            return {
                "decisions": [
                    {
                        "candidate_id": "s/U01",
                        "action": "merge",
                        "target_entry_ids": ["valid-1", "bogus-99"],
                        "verses": [0, 99],
                        "reason": "matched",
                    },
                    {
                        "candidate_id": "s/U02",
                        "action": "merge",
                        "target_entry_ids": ["bogus-only"],
                        "verses": [5, 3],
                        "reason": "invalid target falls back to standalone",
                    },
                ]
            }

    out = dedup.match_chapter_entries(
        book_name="馬太福音",
        chapter=16,
        max_verse=28,
        existing_entries=[{"entry_id": "valid-1", "verses": [1, 4], "title": "t", "intro": "i", "source": "s"}],
        candidates=[
            {"candidate_id": "s/U01", "title": "u1", "raw_unit_title": "u1", "intro": "i", "initial_verses": [1, 1], "claims": []},
            {"candidate_id": "s/U02", "title": "u2", "raw_unit_title": "u2", "intro": "i", "initial_verses": [5, 5], "claims": []},
        ],
        gpt_client=FakeGPT(),
    )
    assert out[0]["action"] == "merge"
    assert out[0]["target_entry_ids"] == ["valid-1"]
    assert out[0]["verses"] == [1, 28]
    assert out[1]["action"] == "standalone"
    assert out[1]["target_entry_ids"] == []
    assert out[1]["verses"] == [5, 5]
