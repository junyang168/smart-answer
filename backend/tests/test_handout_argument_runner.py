import json
from pathlib import Path

from backend.pipeline import handout_argument_runner as R
from backend.pipeline import handout_source as H


def test_segment_and_extract_handout_unit_preserves_layers_and_pages(tmp_path: Path):
    proj = tmp_path / "heb_p27"
    proj.mkdir()
    (proj / "meta.json").write_text(json.dumps({"id": "heb_p27", "project_type": "sermon_note"}), encoding="utf-8")
    (proj / "unified_source.md").write_text(
        """<!-- Page: hebrews_main/handouts/p0028-a.jpeg -->

**來 3:14**
我們若 (ἐάνπερ) 堅持到底、就在基督裡有分了。
我們和基督的關係是有條件的。

<!-- Page: hebrews_main/handouts/p0029-b.jpeg -->

> **【頁首/頁邊筆記整合】**
> * **創世 3:22-24** ➡️ 不自己決定善惡，尊主為大。
""",
        encoding="utf-8",
    )
    pkg = H.build_handout_source_package(proj)

    class FakeGPT:
        def __init__(self):
            self.calls = 0

        def generate_json(self, system_prompt, user_prompt, json_schema):
            self.calls += 1
            if self.calls == 1:
                return {
                    "units": [
                        {
                            "unit_id": "U01",
                            "title": "進入安息與條件性",
                            "passage": "來 3:14",
                            "first_block": "B001",
                            "last_block": "B002",
                            "rationale": "同一主題",
                        }
                    ]
                }
            return {
                "nodes": [
                    {"id": "C001", "kind": "claim", "layer": "printed", "statement": "我們和基督的關係是有條件的。", "at": [1]},
                    {"id": "N1", "kind": "observation", "layer": "margin_note", "statement": "創世 3:22-24：不自己決定善惡，尊主為大。", "at": [2]},
                ],
                "edges": [],
                "question_states": [],
                "gaps": [],
            }

    gpt = FakeGPT()
    units = R.segment_handout_units(pkg, gpt)
    assert len(units) == 1 and units[0]["pages"] == [28, 29]
    cand = R.extract_handout_unit(pkg, units[0], gpt)
    assert cand["source_type"] == "exegesis_handout"
    assert cand["has_audio"] is False
    assert cand["nodes"]["C001"]["layer"] == "printed"
    assert cand["nodes"]["C001"]["pages"] == [28]
    assert cand["nodes"]["N1"]["layer"] == "margin_note"
    assert cand["nodes"]["N1"]["pages"] == [29]
    assert cand["sentences"][0]["time"] == ""
