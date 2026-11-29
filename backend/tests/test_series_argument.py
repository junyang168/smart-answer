import pytest

from backend.pipeline import series_argument as s

SENT = {f"U0{u}#{i}": {"source_id": f"L{u}", "text": "x"} for u in (1, 2, 3) for i in (1, 2)}
CLAIMS = {f"U0{u}/C00{i}": {"unit": f"U0{u}", "statement": "c", "at": [f"U0{u}#{i}"], "top": True}
          for u in (1, 2, 3) for i in (1, 2)}
QUESTION = {"existing_claim": "U01/C001", "statement": "q", "at": ["U01#1"],
            "parts": [{"id": "P1", "statement": "p1"}, {"id": "P2", "statement": "p2"}]}
ANSWERS = {"answers": [{"part": "P1", "existing_claim": "U02/C001", "statement": "a1", "at": ["U02#1"]},
                       {"part": "P2", "existing_claim": "", "statement": "a2", "at": ["U03#1", "U03#2"]}],
           "refutations": [{"id": "R1", "existing_claim": "U03/C002", "statement": "r", "at": ["U03#2"],
                            "supports": "P1", "reason": "r", "attribution": "editorial"}],
           "gaps": []}


def place(cid, to="", stays="", at=None):
    return {"id": cid, "to": to, "stays": stays, "reason": "r", "at": at or [f"{cid[:3]}#1"], "attribution": "editorial"}


def places():
    return {"places": [place("U01/C002", to="A1"), place("U02/C002", to="A2"), place("U03/C001", stays="application")]}


def test_question_needs_distinct_parts():
    s.check_question(QUESTION, SENT, CLAIMS)
    with pytest.raises(ValueError, match="distinct parts"):
        s.check_question({**QUESTION, "parts": []}, SENT, CLAIMS)


def test_answers_need_one_per_part():
    s.check_answers(ANSWERS, QUESTION, SENT, CLAIMS)
    with pytest.raises(ValueError, match="one answer per part"):
        s.check_answers({**ANSWERS, "answers": ANSWERS["answers"][:1]}, QUESTION, SENT, CLAIMS)


def test_an_answer_written_from_his_words_cites_one_lecture():
    bad = {**ANSWERS, "answers": [ANSWERS["answers"][0], {**ANSWERS["answers"][1], "at": ["U02#2", "U03#1"]}]}
    with pytest.raises(ValueError, match="more than one lecture"):
        s.check_answers(bad, QUESTION, SENT, CLAIMS)


def test_a_refutation_supports_a_part():
    bad = {**ANSWERS, "refutations": [{**ANSWERS["refutations"][0], "supports": "A1"}]}
    with pytest.raises(ValueError, match="support one part"):
        s.check_answers(bad, QUESTION, SENT, CLAIMS)


def test_every_top_level_claim_not_reused_gets_a_place():
    nodes = s.series_nodes(QUESTION, ANSWERS)
    s.check_places(places(), nodes, SENT, CLAIMS, QUESTION)
    short = {"places": places()["places"][:2]}
    with pytest.raises(ValueError, match="needs one place"):
        s.check_places(short, nodes, SENT, CLAIMS, QUESTION)


def test_a_place_is_a_target_or_a_reason_to_stay():
    nodes = s.series_nodes(QUESTION, ANSWERS)
    both = places()
    both["places"][0]["stays"] = "application"
    with pytest.raises(ValueError, match="not both"):
        s.check_places(both, nodes, SENT, CLAIMS, QUESTION)
    unknown = places()
    unknown["places"][0]["to"] = "A9"
    with pytest.raises(ValueError, match="unknown series node"):
        s.check_places(unknown, nodes, SENT, CLAIMS, QUESTION)


def test_assemble_links_answers_refutations_and_places_and_counts_units():
    nodes = s.series_nodes(QUESTION, ANSWERS)
    edges, warnings = s.assemble(QUESTION, ANSWERS, places(), nodes, CLAIMS)
    assert [(e["from_id"], e["to_id"]) for e in edges] == [
        ("A1", "Q"), ("A2", "Q"), ("R1", "A1"), ("U01/C002", "A1"), ("U02/C002", "A2")]
    assert warnings == ["A2 is supported by 1 unit(s)", "R1 is supported by 1 unit(s)"]


def test_a_claim_that_answers_or_refutes_inside_its_unit_is_still_top_level(tmp_path):
    import json
    unit = tmp_path / "units" / "U01"
    unit.mkdir(parents=True)
    rows = [{"source_id": "L1", "paragraph": "S0001", "text": t} for t in ("a", "b", "c")]
    nodes = {"C001": {"kind": "claim", "statement": "x", "at": [1]},
             "C002": {"kind": "claim", "statement": "y", "at": [2]},
             "Q001": {"kind": "question", "statement": "q", "at": [3]},
             "N1": {"kind": "position", "statement": "p", "at": [3]}}
    edges = [{"from_id": "C001", "to_id": "Q001", "relation": "answers"},
             {"from_id": "C001", "to_id": "N1", "relation": "refutes"},
             {"from_id": "C002", "to_id": "C001", "relation": "supports"}]
    (unit / "unit-argument.json").write_text(json.dumps({"sentences": rows, "nodes": nodes, "edges": edges}))
    (tmp_path / "segmentation.json").write_text(json.dumps({"units": [{"unit_id": "U01"}], "sources": [{"source_id": "L1"}]}))
    _, _, _, claims, _ = s.load_series(tmp_path)
    assert claims["U01/C001"]["top"] and not claims["U01/C002"]["top"]
