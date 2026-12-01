import json

import pytest

from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline import unit_claim_trim as trim

OLD = "耶穌用人子指自己，都用定冠詞。中文看不出來；應譯成「那一位」。唯一例外是使徒行傳七章56節。"
TAIL = "唯一例外是使徒行傳七章56節。"


def _unit(tmp_path):
    cand = {"version": "unit_argument_candidate_v1", "status": "candidate", "sources": [], "sentences": [],
            "claims": {"C003": {"statement": OLD, "at": [1]}},
            "nodes": {"C003": {"kind": "claim", "statement": OLD, "at": [1]}},
            "edges": [], "question_states": [], "gaps": []}
    artifacts.save(tmp_path / "unit-argument.json", cand)
    receipt = {"candidate_sha256": artifacts.digest(cand), "nodes": 1, "edges": 0, "claims": 1, "sentences_read": 0,
               "groups_read": 1, "status": "candidate"}
    artifacts.save(tmp_path / "unit-argument-receipt.json", receipt)
    artifacts.save(tmp_path / "unit-argument-reading.json", {"old": True})
    (tmp_path / "unit-argument.md").write_text("old", encoding="utf-8")
    (tmp_path / "fidelity").mkdir()
    artifacts.save(tmp_path / "fidelity_summary.json", {"faithful": 1})
    artifacts.save(tmp_path / "fidelity" / "prefilter.json", {"records": 1})
    artifacts.save(tmp_path / "fidelity" / "fidelity-final.json", {"records": []})
    return tmp_path


def test_cut_removes_only_the_last_sentence_and_keeps_the_old_files(tmp_path, monkeypatch):
    monkeypatch.setattr(trim.unit_arg, "render", lambda c, r: "rendered")
    unit = _unit(tmp_path)
    entry = trim.trim(unit, "C003", TAIL, reason="口誤", authorized_by="owner")
    cand = json.loads((unit / "unit-argument.json").read_text())
    assert cand["claims"]["C003"]["statement"] == cand["nodes"]["C003"]["statement"] == OLD[: -len(TAIL)]
    assert OLD.startswith(cand["claims"]["C003"]["statement"])
    receipt = json.loads((unit / "unit-argument-receipt.json").read_text())
    assert receipt["candidate_sha256"] == artifacts.digest(cand) == entry["candidate_sha256_after"] != entry["candidate_sha256_before"]
    # The fidelity files described the old text: moved aside, not deleted, so the check must be run again.
    assert not (unit / "fidelity_summary.json").exists() and not (unit / "fidelity" / "prefilter.json").exists()
    archive = unit / "pre-trim" / entry["candidate_sha256_before"][:12]
    assert (archive / "fidelity_summary.json").exists() and (archive / "unit-argument.json").exists()
    assert json.loads((unit / "trims.json").read_text())[0]["dropped"] == TAIL
    assert (unit / "unit-argument.md").read_text() == "rendered"


@pytest.mark.parametrize("drop", ["不是結尾的一句。", "", "例外是使徒行傳七章56節。", OLD])
def test_refuses_anything_that_is_not_a_clean_cut_of_whole_sentences(tmp_path, drop):
    unit = _unit(tmp_path)
    with pytest.raises(ValueError):
        trim.trim(unit, "C003", drop, reason="x", authorized_by="owner")
    assert (unit / "fidelity_summary.json").exists()  # nothing was moved


def test_refuses_a_candidate_that_no_longer_matches_its_receipt(tmp_path):
    unit = _unit(tmp_path)
    cand = json.loads((unit / "unit-argument.json").read_text())
    cand["claims"]["C003"]["statement"] += "多一句。"
    cand["nodes"]["C003"]["statement"] += "多一句。"
    (unit / "unit-argument.json").write_text(json.dumps(cand, ensure_ascii=False))
    with pytest.raises(ValueError, match="receipt"):
        trim.trim(unit, "C003", TAIL, reason="x", authorized_by="owner")


def test_recheck_refuses_a_unit_whose_fidelity_files_still_describe_a_candidate(tmp_path):
    from backend.pipeline import series_unit_pipeline as pipe
    unit = tmp_path / "unit_argument_series" / "s" / "units" / "U01"
    (unit / "fidelity").mkdir(parents=True)
    artifacts.save(unit / "unit-argument.json", {"nodes": {}, "claims": {}})
    artifacts.save(unit / "fidelity_summary.json", {"faithful": 0})
    with pytest.raises(ValueError, match="move them aside"):
        pipe.recheck_fidelity("s", ["U01"], data_base_dir=tmp_path, gpt_client=object(), opus_judge_client=object())


def test_judge_sees_related_range_words_outside_its_window_and_the_binding_does_not_change():
    from backend.pipeline import argument_fidelity as fidelity

    def sentence(i, text, para):
        return {"source_id": "S", "paragraph": para, "text": text, "start": 0, "end": len(text), "modality": "spoken"}
    rows = [sentence(1, "約有三種。", "P1")] + [sentence(i, f"插話{i}。", f"P{i}") for i in range(2, 12)] \
        + [sentence(12, "希臘文只有這兩個字。", "P12")]
    runs = [{"first": 1, "group": "約的類型", "question": "q"}]
    node = {"kind": "claim", "statement": "約有三種；希臘文只有前兩個字。", "at": [1]}
    base = {"version": "unit_argument_candidate_v1", "sentences": rows, "group_runs": runs, "edges": [],
            "nodes": {"C001": node}, "native_slide_sources": []}
    without = dict(base, claims={"C001": {"statement": node["statement"], "group": "約的類型", "related_ranges": []}})
    withr = dict(base, claims={"C001": {"statement": node["statement"], "group": "約的類型",
                                         "related_ranges": [{"first": "R0001", "last": "R0001"}, {"first": "R0012", "last": "R0012"}]}})
    a = fidelity.records(without)[0]
    b = fidelity.records(withr)[0]
    assert a["related_context"] == ""
    assert "希臘文只有這兩個字" in b["related_context"] and "插話5" not in b["related_context"]
    # prefilter and the saved binding see his_words and context only, so they do not change
    assert (a["his_words"], a["context"]) == (b["his_words"], b["context"])
    assert fidelity.candidate_binding(None, [a]) == fidelity.candidate_binding(None, [b])
    assert "希臘文只有這兩個字" in fidelity.judge_jobs([b])[0]["context"]
    assert fidelity.judge_jobs([a])[0]["context"] == a["context"]
