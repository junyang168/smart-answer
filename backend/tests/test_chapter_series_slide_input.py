import hashlib
import json

import pytest

from backend.pipeline.chapter_series_slide_input import compile_unit
from backend.pipeline.source_projection import project_script


@pytest.fixture
def saved_unit(tmp_path):
    sources, bindings, sentences = [], [], []
    for source_id, text in (("first", "甲句。乙句。"), ("second", "丙句。丁句。")):
        script = [{"index": 1, "text": text, "start_time": 10, "end_time": 16}]
        path = tmp_path / f"{source_id}.json"
        path.write_text(json.dumps({"script": script}, ensure_ascii=False))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        sources.append({"source_id": source_id, "file": str(path), "sha256": digest})
        bindings.append({"source_id": source_id, "file_sha256": digest,
                         "body_sha256": project_script(script).body_sha256})
        for index in range(2):
            start = index * 3
            sentences.append({"source_id": source_id, "paragraph": "S0001", "modality": "spoken",
                              "sentence_id": f"S0001#{index + 1:03}",
                              "start": start, "end": start + 3, "text": text[start:start + 3]})
    # Catalog order need not be the unit's playback order.
    unit = tmp_path / "units" / "U01"
    unit.mkdir(parents=True)
    (tmp_path / "segmentation.json").write_text(json.dumps({
        "sources": sources[::-1],
        "units": [{"unit_id": "U01", "title": "跨講論證", "passage": "太10:1–23"}],
    }))
    (unit / "unit-argument.json").write_text(json.dumps({
        "sources": bindings, "sentences": sentences,
        "nodes": {"C1": {"at": [2]}, "C2": {"at": [3]}},
        "edges": [{"from_id": "C1", "to_id": "C2", "at": [2, 3]}],
    }))
    return tmp_path


def test_cross_recording_keeps_unit_and_graph_while_localizing_slide_sentences(saved_unit):
    packet = compile_unit(saved_unit, "U01", "mat-10-1-23")
    first, second = packet["parts"]
    assert [first["source_id"], second["source_id"]] == ["first", "second"]
    assert first["sentence_positions"][2] == "S0002"
    assert second["sentence_positions"][3] == "S0001"
    assert first["selection"]["subunit"] == second["selection"]["subunit"]
    assert first["selection"]["pieces"][0]["sentences"][1] == {"start": 13, "end": 16, "text": "乙句。"}
    assert packet["argument"]["edges"][0]["at"] == [2, 3]


def test_rejects_changed_transcript(saved_unit):
    (saved_unit / "second.json").write_text("{}")
    with pytest.raises(ValueError, match="Bound source changed: second"):
        compile_unit(saved_unit, "U01", "mat-10-1-23")


def test_rejects_saved_sentence_that_does_not_match_source(saved_unit):
    path = saved_unit / "units" / "U01" / "unit-argument.json"
    saved = json.loads(path.read_text())
    saved["sentences"][0]["text"] = "不是原文"
    path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="Source sentence changed"):
        compile_unit(saved_unit, "U01", "mat-10-1-23")
