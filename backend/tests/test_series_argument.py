import pytest

from backend.pipeline import series_argument as s

SENT = {f"U0{u}#{i}": {"source_id": f"L{u}", "text": "x"} for u in (1, 2, 3) for i in (1, 2)}
CLAIMS = {f"U0{u}/C00{i}": {"unit": f"U0{u}", "statement": "c", "at": [f"U0{u}#{i}"], "top": True}
          for u in (1, 2, 3) for i in (1, 2)}
QUESTION = {"existing_claim": "U01/C001", "statement": "q", "at": ["U01#1"],
            "parts": [{"id": "P1", "statement": "p1"}, {"id": "P2", "statement": "p2"}]}
ANSWERS = {"answers": [{"part": "P1", "existing_claim": "U02/C001", "statement": "a1", "at": ["U02#1"]},
                       {"part": "P2", "existing_claim": "", "statement": "a2", "at": ["U03#1", "U03#2"]}],
           "gaps": []}
POSITIONS = {"U03/N1": {"unit": "U03", "statement": "v", "at": ["U03#2"], "refuted_by": []}}
REFUTATIONS = {"refutations": [{"id": "R1", "positions": ["U03/N1"], "existing_claim": "U03/C002", "statement": "r", "at": ["U03#2"],
                                "supports": "P1", "reason": "r", "attribution": "editorial"}]}


def place(cid, to="", stays="", at=None):
    return {"id": cid, "to": to, "stays": stays, "reason": "r", "at": at or [f"{cid[:3]}#1"], "attribution": "editorial"}


def places():
    return {"places": [place("U01/C002", to="A1"), place("U02/C002", to="A2"), place("U03/C001", stays="application")]}


CANDS = {"U01/C002": ["A1", "R1"], "U02/C002": ["A2", "A1"], "U03/C001": ["A1", "A2"]}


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
    s.check_refutations(REFUTATIONS, QUESTION, SENT, CLAIMS, POSITIONS)
    bad = {"refutations": [{**REFUTATIONS["refutations"][0], "supports": "A1"}]}
    with pytest.raises(ValueError, match="support one part"):
        s.check_refutations(bad, QUESTION, SENT, CLAIMS, POSITIONS)


def test_a_refutation_merges_recorded_views_and_uses_each_once():
    twice = {"refutations": [REFUTATIONS["refutations"][0], {**REFUTATIONS["refutations"][0], "id": "R2"}]}
    with pytest.raises(ValueError, match="at most one refutation"):
        s.check_refutations(twice, QUESTION, SENT, CLAIMS, POSITIONS)
    unknown = {"refutations": [{**REFUTATIONS["refutations"][0], "positions": ["U09/N9"]}]}
    with pytest.raises(ValueError, match="at most one refutation"):
        s.check_refutations(unknown, QUESTION, SENT, CLAIMS, POSITIONS)


def test_only_top_level_claims_not_already_series_nodes_are_placed():
    nodes = s.series_nodes(QUESTION, ANSWERS, REFUTATIONS)
    assert s.to_place(CLAIMS, nodes, QUESTION) == ["U01/C002", "U02/C002", "U03/C001"]


def test_check_answers_allows_unanswered_part_when_documented_in_gaps():
    partial = {
        "answers": [ANSWERS["answers"][1]],
        "gaps": [{"at": ["U01#1"], "description": "P1：講員未歸結此分句。"}],
    }
    s.check_answers(partial, QUESTION, SENT, CLAIMS)
    with pytest.raises(ValueError, match="need one answer per part"):
        s.check_answers({"answers": [ANSWERS["answers"][1]], "gaps": []}, QUESTION, SENT, CLAIMS)


def test_a_place_is_one_of_its_own_candidates_or_a_reason_to_stay():
    s.check_places(places(), CANDS, SENT)
    with pytest.raises(ValueError, match="needs one place"):
        s.check_places({"places": places()["places"][:2]}, CANDS, SENT)
    both = places()
    both["places"][0]["stays"] = "application"
    with pytest.raises(ValueError, match="not both"):
        s.check_places(both, CANDS, SENT)
    outside = places()
    outside["places"][1]["to"] = "R1"
    with pytest.raises(ValueError, match="not one of its candidates"):
        s.check_places(outside, CANDS, SENT)


def test_rank_asks_jev_once_per_claim_and_keeps_its_scores(monkeypatch):
    from backend.pipeline import claim_flash_common as f
    nodes = s.series_nodes(QUESTION, ANSWERS, REFUTATIONS)
    seen = []

    def fake(root, ports, state, questions, **kw):
        seen.append((state["claim"], sorted(questions)))
        return {q: 0.1 * (i + 1) for i, q in enumerate(sorted(questions))}
    monkeypatch.setattr(f, "jev", fake)
    scores = s.rank("r", None, ["U01/C002"], CLAIMS, SENT, nodes)
    assert seen == [("c", ["T0", "T1", "T2"])]
    assert scores == {"U01/C002": {"A1": 0.1, "A2": 0.2, "R1": 0.3}}


def test_assemble_links_answers_refutations_and_places_and_counts_units():
    nodes = s.series_nodes(QUESTION, ANSWERS, REFUTATIONS)
    edges, warnings = s.assemble(QUESTION, REFUTATIONS, places()["places"], nodes, CLAIMS)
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
    edges = [{"from_id": "C001", "to_id": "Q001", "relation": "answers", "reason": "r", "at": [1]},
             {"from_id": "C001", "to_id": "N1", "relation": "refutes", "reason": "r", "at": [1]},
             {"from_id": "C002", "to_id": "C001", "relation": "supports", "reason": "r", "at": [2]}]
    (unit / "unit-argument.json").write_text(json.dumps({"sentences": rows, "nodes": nodes, "edges": edges}))
    (tmp_path / "segmentation.json").write_text(json.dumps({"units": [{"unit_id": "U01"}], "sources": [{"source_id": "L1"}]}))
    _, _, _, claims, _, positions = s.load_series(tmp_path)
    assert claims["U01/C001"]["top"] and not claims["U01/C002"]["top"]
    assert [b["claim"] for b in positions["U01/N1"]["refuted_by"]] == ["U01/C001"]


def test_two_claims_of_one_unit_may_support_one_node():
    two = {"places": [place("U01/C002", to="A1"), place("U02/C002", to="A1"), place("U03/C001", stays="application")]}
    s.check_places(two, CANDS, SENT, taken=["A1"])


def test_a_refutation_only_its_own_unit_supports_is_demoted_to_its_claim():
    nodes = s.series_nodes(QUESTION, ANSWERS, REFUTATIONS)
    edges = [{"from_id": "A1", "to_id": "Q"}, {"from_id": "R1", "to_id": "A1"},
             {"from_id": "U03/C001", "to_id": "R1"}, {"from_id": "U01/C002", "to_id": "A1"}]
    kept, out, demoted = s.demote(nodes, edges, CLAIMS)
    assert "R1" not in kept and demoted == ["R1"]
    assert [(e["from_id"], e["to_id"]) for e in out] == [("A1", "Q"), ("U03/C002", "A1"), ("U01/C002", "A1")]


def test_verify_relabels_an_explicit_edge_his_words_do_not_connect():
    from backend.pipeline import series_argument_verify as v
    series = {"edges": [{"from_id": "U01/C001", "to_id": "A1", "attribution": "explicit"},
                        {"from_id": "U02/C001", "to_id": "A1", "attribution": "explicit"}]}
    result = {"all": [{"edge_id": "E01", "final": {"attribution_ok": False}, "judge": "claude"},
                      {"edge_id": "E02", "final": {"attribution_ok": True}, "judge": "gpt"}]}
    changes = v.relabel_attribution(series, result)
    assert [e["attribution"] for e in series["edges"]] == ["editorial", "explicit"]
    assert changes == [{"edge_id": "E01", "from": "U01/C001", "to": "A1", "before": "explicit",
                        "after": "editorial", "judge": "claude"}]


def test_edge_key_ignores_attribution_but_not_reason():
    from backend.pipeline import series_argument_verify as v
    e = {"from_id": "U01/C001", "to_id": "A1", "relation": "supports", "reason": "r", "at": ["U01#2", "U01#1"],
         "attribution": "explicit"}
    assert v.edge_key(e) == v.edge_key({**e, "attribution": "editorial", "at": ["U01#1", "U01#2"]})
    assert v.edge_key(e) != v.edge_key({**e, "reason": "other"})


def test_a_claim_cannot_be_both_an_answer_and_a_refutation():
    import pytest
    from backend.pipeline.series_argument import check_refutations
    sentences = {"U09#1": {"source_id": "L2", "unit": "U09", "text": "x"}}
    claims = {"U09/C001": {"unit": "U09", "statement": "s", "at": ["U09#1"]}}
    positions = {"U09/N2": {"unit": "U09"}}
    question = {"parts": [{"id": "P1", "statement": "q"}]}
    r = {"refutations": [{"id": "R1", "positions": ["U09/N2"], "existing_claim": "U09/C001", "statement": "s",
                          "at": ["U09#1"], "supports": "P1", "reason": "r", "attribution": "editorial"}]}
    check_refutations(r, question, sentences, claims, positions)
    with pytest.raises(ValueError, match="one series node only"):
        check_refutations(r, question, sentences, claims, positions,
                          {"answers": [{"part": "P1", "existing_claim": "U09/C001"}]})


def test_a_part_may_have_two_answers_from_two_places():
    import pytest
    from backend.pipeline.series_argument import check_answers, series_nodes
    sentences = {"U07#1": {"source_id": "L1", "unit": "U07", "text": "x"},
                 "U11#1": {"source_id": "L2", "unit": "U11", "text": "y"}}
    claims = {"U07/C019": {"unit": "U07", "statement": "a", "at": ["U07#1"]},
              "U11/C018": {"unit": "U11", "statement": "b", "at": ["U11#1"]}}
    question = {"parts": [{"id": "P1", "statement": "q1"}, {"id": "P2", "statement": "q2"}]}
    two = {"answers": [{"part": "P2", "existing_claim": "U11/C018", "statement": "b", "at": ["U11#1"]},
                       {"part": "P1", "existing_claim": "U07/C019", "statement": "a", "at": ["U07#1"]},
                       {"part": "P1", "existing_claim": "U11/C018", "statement": "b", "at": ["U11#1"]}], "gaps": []}
    with pytest.raises(ValueError, match="same Claim"):
        check_answers(two, question, sentences, claims)
    two["answers"][0] = {"part": "P2", "existing_claim": "", "statement": "c", "at": ["U07#1"]}
    check_answers(two, question, sentences, claims)
    nodes = series_nodes(question, two, {"refutations": []})
    assert [(k, n["part"]) for k, n in nodes.items()] == [("A1", "P1"), ("A2", "P1"), ("A3", "P2")]
    three = {"answers": two["answers"] + [{"part": "P1", "existing_claim": "", "statement": "d", "at": ["U07#1"]}],
             "gaps": []}
    with pytest.raises(ValueError, match="two at most"):
        check_answers(three, question, sentences, claims)
