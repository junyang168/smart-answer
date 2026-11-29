import pytest

from backend.pipeline import series_argument as s

SENT = {f"U0{u}#{i}": {"source_id": f"L{u}", "text": "x"} for u in (1, 2, 3) for i in (1, 2)}
CLAIMS = {f"U0{u}/C001": {"unit": f"U0{u}", "statement": "c", "at": [f"U0{u}#1"], "top": True} for u in (1, 2, 3)}
PLACES = [{"id": "U01/C001", "place": "series", "note": "n"}, {"id": "U02/C001", "place": "series", "note": "n"},
          {"id": "U03/C001", "place": "application", "note": "n"}]


def answer(**over):
    base = {
        "question": {"existing_claim": "", "statement": "q", "at": ["U01#1"]},
        "series_claims": [{"id": "S1", "existing_claim": "", "statement": "a", "at": ["U03#2"]}],
        "edges": [
            {"from_id": "U01/C001", "to_id": "S1", "relation": "supports", "reason": "r", "at": ["U01#1"], "attribution": "editorial"},
            {"from_id": "U02/C001", "to_id": "S1", "relation": "supports", "reason": "r", "at": ["U02#1"], "attribution": "explicit"},
            {"from_id": "S1", "to_id": "Q", "relation": "answers", "reason": "r", "at": ["U03#2"], "attribution": "explicit"},
        ],
        "unit_claims": [dict(p) for p in PLACES],
        "gaps": [],
    }
    base.update(over)
    return base


def test_accepts_a_claim_supported_by_two_units():
    assert set(s.check(answer(), SENT, CLAIMS)) == {"S1"}


def test_rejects_a_series_claim_supported_by_one_unit():
    a = answer()
    a["edges"] = [a["edges"][0], a["edges"][2]]
    with pytest.raises(ValueError, match="needs two"):
        s.check(a, SENT, CLAIMS)


def test_rejects_sentences_outside_the_input():
    a = answer(series_claims=[{"id": "S1", "existing_claim": "", "statement": "a", "at": ["U09#7"]}])
    with pytest.raises(ValueError, match="outside the input"):
        s.check(a, SENT, CLAIMS)


def test_rejects_a_series_claim_citing_two_lectures():
    a = answer(series_claims=[{"id": "S1", "existing_claim": "", "statement": "a", "at": ["U01#2", "U03#2"]}])
    with pytest.raises(ValueError, match="more than one lecture"):
        s.check(a, SENT, CLAIMS)


def test_rejects_an_edge_into_a_unit_claim():
    a = answer()
    a["edges"].append({"from_id": "S1", "to_id": "U02/C001", "relation": "supports", "reason": "r", "at": ["U02#1"], "attribution": "editorial"})
    with pytest.raises(ValueError, match="points into a unit"):
        s.check(a, SENT, CLAIMS)


def test_rejects_a_top_level_claim_left_without_a_place():
    a = answer(unit_claims=[dict(p) for p in PLACES[:2]])
    with pytest.raises(ValueError, match="needs one place"):
        s.check(a, SENT, CLAIMS)


def test_rejects_a_series_place_without_an_edge():
    places = [dict(p) for p in PLACES]
    places[2]["place"] = "series"
    with pytest.raises(ValueError, match="disagrees"):
        s.check(answer(unit_claims=places), SENT, CLAIMS)


def test_a_reused_unit_claim_counts_its_own_unit_and_is_placed():
    a = answer(series_claims=[{"id": "S1", "existing_claim": "U03/C001", "statement": "c", "at": ["U03#1"]}])
    a["edges"] = [a["edges"][0], a["edges"][2]]
    places = [dict(p) for p in PLACES]
    places[1]["place"] = "unit_only"
    places[2]["place"] = "series"
    a["unit_claims"] = places
    assert set(s.check(a, SENT, CLAIMS)) == {"S1"}


def test_rejects_an_edge_naming_the_reused_claim_instead_of_its_series_id():
    a = answer(series_claims=[{"id": "S1", "existing_claim": "U03/C001", "statement": "c", "at": ["U03#1"]}])
    a["edges"].append({"from_id": "U03/C001", "to_id": "Q", "relation": "answers", "reason": "r", "at": ["U03#1"], "attribution": "explicit"})
    with pytest.raises(ValueError, match="series id S1"):
        s.check(a, SENT, CLAIMS)


def test_normalize_renames_a_reused_claim_drops_its_self_loop_and_places_it():
    a = answer(series_claims=[{"id": "S1", "existing_claim": "U03/C001", "statement": "c", "at": ["U03#1"]}])
    a["edges"] += [{"from_id": "U03/C001", "to_id": "S1", "relation": "supports", "reason": "r", "at": ["U03#1"], "attribution": "explicit"}]
    a["edges"][2] = {**a["edges"][2], "from_id": "U03/C001"}
    fixed, changes = s.normalize(a)
    assert [(e["from_id"], e["to_id"]) for e in fixed["edges"]] == [("U01/C001", "S1"), ("U02/C001", "S1"), ("S1", "Q")]
    assert [u["place"] for u in fixed["unit_claims"]][2] == "series"
    assert len(changes) == 3
    assert set(s.check(fixed, SENT, CLAIMS)) == {"S1"}


def test_the_question_claim_is_placed_by_being_the_question():
    a = answer(question={"existing_claim": "U03/C001", "statement": "q", "at": ["U03#1"]})
    a["edges"][2] = {**a["edges"][2], "to_id": "U03/C001"}
    fixed, changes = s.normalize(a)
    assert ("S1", "Q") in [(e["from_id"], e["to_id"]) for e in fixed["edges"]]
    assert fixed["unit_claims"][2]["place"] == "series"
    assert set(s.check(fixed, SENT, CLAIMS)) == {"S1"}
