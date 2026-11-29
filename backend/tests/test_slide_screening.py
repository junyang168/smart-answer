import hashlib
import json

import pytest

from backend.pipeline import argument_source
from backend.pipeline import claim_unit_plan as unit
from backend.pipeline import evidence_refresh as e
from backend.pipeline import slide_screening as screening


def test_items_join_wrapped_lines_and_keep_list_entries():
    md = ("太23:2-4\n\n|  |  |\n| --- | --- |\n| 【綠】A.他們坐在摩西的位上【/綠】 | 諷刺 |\n"
          "叫你們的信心既被試驗，可以在耶穌基督顯現（ἐν ἀποκαλύψει Ἰησοῦ Χριστοῦ）\n的時候得著稱讚。\n"
          "選民：基督徒 太24:22, 24, 31; 可\n13:20, 22, 27\n"
          "1. 耶穌沒有回答門徒\n   有關聖殿被毀。\n2. 沒有聖經根據。\n21 大災難")
    assert screening.items(md) == [
        "太23:2-4", "A.他們坐在摩西的位上 | 諷刺",
        "叫你們的信心既被試驗，可以在耶穌基督顯現（ἐν ἀποκαλύψει Ἰησοῦ Χριστοῦ）的時候得著稱讚。",
        "選民：基督徒 太24:22, 24, 31; 可13:20, 22, 27",
        "1. 耶穌沒有回答門徒有關聖殿被毀。", "2. 沒有聖經根據。", "21 大災難"]


def test_pasted_slide_lines_leave_his_words_but_his_bold_sentence_stays():
    text = ("原來是怎麼回事呢？\n\n太23:2-4 \nA. 他們坐(ἐκάθισαν 記述式, 過去時式)在摩西的位上,      諷刺\n"
            "*主的日子 \n**這個觀點沒有聖經的根據**，很重要。我們不是自己想出神學出來的，我們是根據聖經，找聖經的證據。\n"
            "原來是這樣，那個動詞是過去式。")
    lines = {screening._norm(i) for i in ["太23:2-4", "A.他們坐(ἐκάθισαν 記述式，過去時式)在摩西的位上． | 諷刺"]}
    words, removed = screening.spoken(text, lines)
    assert [r.strip()[:5] for r in removed] == ["太23:2", "A. 他們", "*主的日子"]
    assert "這個觀點沒有聖經的根據" in words and "那個動詞是過去式" in words


class Jev:
    """Scores by keyword: an item containing a word in `low` is reported missing."""
    def __init__(self, low=()):
        self.low, self.calls = set(low), 0

    def judge_preflight(self):
        pass

    def judge(self, request):
        self.calls += 1
        item = request["state"]["slide_item"]
        bad = any(w in item for w in self.low)
        return {"model": e.MODEL, "answers": {
            "missing": {"type": "noul", "noul": 0.2 if bad else 0.9},
            "different": {"type": "noul", "noul": 0.9}}}


def _package(path, extra=None):
    paragraphs = [dict(paragraph_id=pid, text=t, start_ms=None, end_ms=None, timing_status="unresolved")
                  for pid, t in [("10", "前一段：可十三章五節和二十三節都說你們要謹慎，首尾呼應。"),
                                 ("20", "你看，這世代是耶穌在世的時代，你可以看很多證據。"),
                                 ("30", "最後一段。")]]
    def event(eid, pid, md=None):
        ev = dict(item="L", event_id=eid, time_ms=1, paragraph_bindings=[{"paragraph_id": pid}],
                  input_form="reviewed_markdown" if md else "original_png")
        payload = (md or "png").encode()
        ev.update(material_sha256=hashlib.sha256(payload).hexdigest(), payload_sha256=hashlib.sha256(payload).hexdigest())
        ev.update({"markdown": md} if md else {"png_base64": "cG5n"})
        return ev
    events = [event("covered", "20", "可13:5 你們要謹慎\n可13:23 你們要謹慎"),
              event("adds", "20", "這世代＝耶穌在世的世代（太11:16; 12:41-42;\n23:36）"),
              event("diagram", "30")]
    doc = dict(schema_version=argument_source.SCHEMA_VERSION, item="L", paragraphs=paragraphs,
               source_body_sha256=argument_source._sha256_json(paragraphs), visual_content_sha256=None,
               visual_source_attestations={}, visual_blocks=[],
               native_slides={"editor_version": "v", "events": events, "pending_events": []}, **(extra or {}))
    path.write_text(json.dumps(doc, ensure_ascii=False))
    return doc


def test_screen_keeps_diagrams_and_adding_slides_and_reuses_saved_verdicts(tmp_path):
    path = tmp_path / "L1-x.json"
    doc = _package(path)
    jev = Jev(low={"太11:16"})
    record = screening.screen(path, jev)
    decided = {v["event_id"]: v for v in record["events"]}
    assert decided["covered"]["decision"] == "leave_out"
    assert decided["covered"]["reference_paragraph_ids"] == ["10", "20"]  # the paragraph before counts
    assert decided["adds"]["decision"] == "keep" and len(decided["adds"]["items"]) == 1
    assert decided["diagram"]["decision"] == "keep" and decided["diagram"]["reason"] == "diagram"
    calls = jev.calls
    assert screening.screen(path, jev) == record and jev.calls == calls
    assert [ev["event_id"] for ev in screening.admitted_events(doc, path)] == ["adds", "diagram"]


def test_admitted_events_fail_closed(tmp_path):
    path = tmp_path / "L1-x.json"
    doc = _package(path)
    with pytest.raises(ValueError, match="no screening record"):
        screening.admitted_events(doc, path)
    screening.screen(path, Jev())
    changed = json.loads(json.dumps(doc))
    changed["native_slides"]["events"][0]["material_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="material changed"):
        screening.admitted_events(changed, path)
    _package(path, {"stats": {}})  # snapshot bytes changed after screening
    with pytest.raises(ValueError, match="does not belong"):
        screening.admitted_events(doc, path)


def test_unit_plan_reads_only_admitted_slides(tmp_path):
    path = tmp_path / "L1-x.json"
    _package(path)
    screening.screen(path, Jev(low={"太11:16"}))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"sources": [dict(source_id="L", file=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(), ranges=[dict(first="S0001", last="S0003")])]}))
    reading = unit.read_unit(manifest)
    slides = [s["visual_locator"] for s in reading.sentences if s.get("native_slide")]
    assert slides == ["slide:adds", "slide:diagram"]
    assert reading.sources[0]["slide_screening_sha256"] == hashlib.sha256(
        screening.screening_path(path).read_bytes()).hexdigest()
