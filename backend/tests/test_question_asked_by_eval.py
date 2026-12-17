import json
from pathlib import Path

import pytest

from backend.pipeline import question_asked_by_eval as ev


def sent(*texts):
    return [{"text": t, "sentence_id": f"S#{i}"} for i, t in enumerate(texts, 1)]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("聽眾問: 那能不能理解成說靈魂得救？", "audience"),
        ("**聽眾：**押沙龍打仗被殺的時候", "audience"),
        ("(聽眾插話: 那是決定性的勝利。)", "audience"),
        ("（會眾提問：）可能有點差距。", "audience"),
        ("觀眾：「可不可以稍微推廣一下？」", "audience"),
        ("听众: 神沒有審判她", "audience"),
        ("（問：）王教授你曾經提過", "audience"),
        ("**教授：**可是問題在哪裡？", "self"),
        ("答：對，我知道", "self"),
    ],
)
def test_label_forms_are_read(text, expected):
    labels = ev.labels_in(text)
    assert labels and labels[0][1] == expected


def test_unlabeled_sentence_has_no_label():
    assert ev.labels_in("我們來看啊，關於離婚的問題，法利賽人質問：『人是否可以離婚？』") == []


def test_anchor_label_decides_and_earlier_label_carries_over_within_lookback():
    s = sent("教授: 對啊，", "聽眾: 這個身體指全人？", "對啊。")
    assert ev.label_speaker(s, [2]) == ("audience", "label@2")
    assert ev.label_speaker(s, [3]) == ("audience", "label@2")
    far = sent("聽眾問: 為什麼？", "a", "b", "c", "d")
    assert ev.label_speaker(far, [5])[0] == "unknown"


def test_professor_label_on_the_anchor_wins_over_nearby_audience_label():
    s = sent("**教授：**可是問題在哪裡？", "很多人這麼做，沒有出現。", "聽眾：嗯")
    assert ev.label_speaker(s, [1]) == ("self", "label@1")


def key():
    return {
        "status": "draft_owner_unsigned",
        "items": [
            {"series": "s", "unit": "U1", "question_id": "Q1", "asked_by": "self", "basis": "context", "confidence": "high", "statement": "a"},
            {"series": "s", "unit": "U1", "question_id": "N1", "asked_by": "audience", "basis": "label", "confidence": "high", "statement": "b"},
            {"series": "s", "unit": "U1", "question_id": "N2", "asked_by": "quoted", "basis": "context", "confidence": "high", "statement": "c"},
            {"series": "s", "unit": "U1", "question_id": "N3", "asked_by": "audience", "basis": "quote_marks", "confidence": "needs_owner", "statement": "d"},
        ],
    }


def test_grade_counts_errors_by_kind_and_keeps_needs_owner_out_of_the_score():
    preds = {
        "s/U1/Q1": {"asked_by": "audience"},
        "s/U1/N1": {"asked_by": "self"},
        "s/U1/N2": {"asked_by": "unknown"},
        "s/U1/N3": {"asked_by": "self"},
    }
    g = ev.grade(preds, key())
    assert g["scored"] == 3 and g["correct"] == 0
    assert g["self_as_audience"] == 1 and g["audience_as_self"] == 1 and g["unknown"] == 1
    assert g["needs_owner"] == [{"id": "s/U1/N3", "key_leaning": "audience", "got": "self", "note": ""}]


def test_grade_marks_missing_predictions():
    g = ev.grade({}, key())
    assert g["missing"] == 3 and g["correct"] == 0


def test_load_key_rejects_duplicates_and_bad_values(tmp_path):
    k = key()
    k["items"].append(dict(k["items"][0]))
    p = tmp_path / "k.json"
    p.write_text(json.dumps(k), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        ev.load_key(p)
    k = key()
    k["items"][0]["asked_by"] = "professor"
    p.write_text(json.dumps(k), encoding="utf-8")
    with pytest.raises(ValueError, match="bad key item"):
        ev.load_key(p)


def test_draft_key_in_repo_is_well_formed_and_not_yet_signed():
    k = ev.load_key()
    assert k["status"] == "draft_owner_unsigned"
    assert len(k["items"]) == 51
    assert any(i["confidence"] == "needs_owner" for i in k["items"])


def test_label_baseline_never_calls_an_audience_question_the_professors():
    data = Path(ev.DEFAULT_DATA_BASE_DIR)
    if not data.is_dir():
        pytest.skip("production data not available")
    k = ev.load_key()
    if ev.check_key_against_data(k, data):
        pytest.skip("key drifted from saved units")
    g = ev.grade(ev.label_baseline(k, data), k)
    assert g["audience_as_self"] == 0 and g["wrong"] == 0
    assert g["by_basis"]["label"]["correct"] == g["by_basis"]["label"]["scored"]
