import json
from types import SimpleNamespace

import pytest

from backend.pipeline import series_theme as st


def _unit(tmp_path, uid, title, passage, nodes, edges=(), states=()):
    folder = tmp_path / "units" / uid
    folder.mkdir(parents=True)
    rows = [{"source_id": "L1", "paragraph": f"S{i:04d}", "paragraph_id": str(i), "start_ms": i * 1000, "text": f"{uid}句{i}。"}
            for i in range(1, 7)]
    (folder / "unit-argument.json").write_text(json.dumps(
        {"sentences": rows, "nodes": nodes, "edges": list(edges), "question_states": list(states)}))
    return {"unit_id": uid, "title": title, "passage": passage}


def _series(tmp_path):
    units = [
        _unit(tmp_path, "U01", "甲", "太1", {
            "Q1": {"kind": "question", "statement": "這個約是什麼？", "at": [1]},
            "C1": {"kind": "claim", "statement": "約是宗主國與附庸國的約。", "at": [2]},
            "C2": {"kind": "claim", "statement": "理由。", "at": [3]}},
            edges=[{"from_id": "C2", "to_id": "C1", "relation": "supports"}],
            states=[{"question_id": "Q1", "state": "answered", "remaining": ""}]),
        _unit(tmp_path, "U02", "乙", "太2", {"C1": {"kind": "claim", "statement": "新約要赦罪。", "at": [2]}}),
        _unit(tmp_path, "U03", "丙", "太3", {"C1": {"kind": "claim", "statement": "香膏不是浪費。", "at": [4]}}),
    ]
    (tmp_path / "segmentation.json").write_text(json.dumps({"series": "測試", "units": units}))
    return tmp_path


def test_cards_hold_the_questions_and_only_the_top_level_conclusions(tmp_path):
    seg, cards, sentences, claims, shas, questions = st.load_cards(_series(tmp_path))
    u1 = cards[0]
    assert [q["id"] for q in u1["questions"]] == ["U01/Q1"] and u1["questions"][0]["state"] == "answered"
    assert [c["id"] for c in u1["conclusions"]] == ["U01/C1"]  # C2 supports C1, so it is not a conclusion
    assert claims["U01/C1"]["at"] == ["U01#2"] and sentences["U01#2"]["unit"] == "U01"
    assert questions == {"U01/Q1": {"unit": "U01", "at": ["U01#1"]}}


def _themes(**kw):
    t = {"id": "T1", "question": {"statement": "這個約是什麼？", "source": "unit_question", "ref": "U01/Q1"},
         "members": [{"unit": "U01", "part": "是宗主國的約", "claims": ["U01/C1"]},
                     {"unit": "U02", "part": "要赦罪", "claims": ["U02/C1"]}]}
    t.update(kw)
    return {"themes": [t], "none_reason": ""}


def test_check_themes_accepts_a_question_he_asked_and_two_units(tmp_path):
    seg, cards, sentences, claims, shas, questions = st.load_cards(_series(tmp_path))
    st.check_themes(_themes(), cards, sentences, claims, questions)
    st.check_themes({"themes": [], "none_reason": "各講各的經文"}, cards, sentences, claims, questions)


@pytest.mark.parametrize("change, message", [
    (lambda t: t["members"].pop(), "two or more"),
    (lambda t: t["question"].update(ref="U03/Q9"), "not a question of one"),
    (lambda t: t["question"].update(source="his_words", ref="U03/C1"), "not in one of its member units"),
    (lambda t: t["members"][1].update(claims=["U01/C1"]), "not that unit's"),
    (lambda t: t["members"][0].update(unit="U09"), "two or more"),
])
def test_check_themes_rejects_what_it_should(tmp_path, change, message):
    seg, cards, sentences, claims, shas, questions = st.load_cards(_series(tmp_path))
    r = _themes()
    change(r["themes"][0])
    with pytest.raises(ValueError, match=message):
        st.check_themes(r, cards, sentences, claims, questions)


def test_no_theme_needs_a_reason(tmp_path):
    seg, cards, sentences, claims, shas, questions = st.load_cards(_series(tmp_path))
    with pytest.raises(ValueError, match="needs a reason"):
        st.check_themes({"themes": [], "none_reason": ""}, cards, sentences, claims, questions)


def test_run_adds_a_member_drops_a_wrong_one_and_lists_units_without_theme(tmp_path, monkeypatch):
    series = _series(tmp_path / "s")
    replies = {
        "themes": _themes(),
        "members": {"decisions": [{"unit": "U03", "theme": "T1", "member": True, "part": "香膏與約", "claims": ["U03/C1"],
                                   "reason": ""}]},
        "split": {"items": [{"theme": "T1", "verdict": "question", "detail": "共同的問題"}]},
        "check": {"items": [{"theme": "T1", "unit": "U01", "verdict": "holds", "detail": "a"},
                            {"theme": "T1", "unit": "U02", "verdict": "weak", "detail": "b"},
                            {"theme": "T1", "unit": "U03", "verdict": "wrong", "detail": "只是同一個詞"}]},
    }
    asked = {}

    def fake_step(root, name, ports, content, schema, prompt, check, unchanged):
        check(replies[name])
        asked[name] = content
        return replies[name]

    monkeypatch.setattr(st, "_step", fake_step)
    monkeypatch.setattr(st, "rank", lambda root, ports, wanted, claims, sentences, nodes, noul=None:
                        {c: {"T1": 0.9} for c in wanted})
    out = st.run(series, tmp_path / "out", SimpleNamespace(identity={"gpt": "x"}))
    result = json.loads((tmp_path / "out" / "themes.json").read_text())
    (theme,) = result["themes"]
    assert [m["unit"] for m in theme["members"]] == ["U01", "U02"]  # U03 was added, then judged wrong and dropped
    assert {m["unit"]: m["verdict"] for m in theme["members"]} == {"U01": "holds", "U02": "weak"}
    assert result["units_without_theme"] == ["U03"] and out["themes"][0]["units"] == ["U01", "U02"]
    assert theme["question"]["at"] == ["U01#1"] and theme["members"][0]["at"] == ["U01#2"]  # the program wrote them
    assert [u["unit"] for u in asked["members"]["units"]] == ["U03"]  # only the unit that is not yet a member is asked


def test_merge_folds_sub_questions_into_one_theme():
    from backend.pipeline.series_theme import merge
    themes = {
        "T1": {"id": "T1", "question": {"statement": "a", "source": "unit_question", "ref": "U02/Q004", "at": []},
               "members": [dict(unit="U02", part="p1", claims=["U02/C001"], at=["U02#1"], how="found"),
                           dict(unit="U03", part="p2", claims=["U03/C001"], at=["U03#1"], how="found")]},
        "T2": {"id": "T2", "question": {"statement": "b", "source": "unit_question", "ref": "U04/Q002", "at": []},
               "members": [dict(unit="U03", part="p3", claims=["U03/C002"], at=["U03#2"], how="found"),
                           dict(unit="U04", part="p4", claims=["U04/C001"], at=["U04#1"], how="found")]},
        "T3": {"id": "T3", "question": {"statement": "c", "source": "editorial", "ref": "", "at": []},
               "members": []},
    }
    groups = [{"question": {"statement": "big", "source": "unit_question", "ref": "U02/Q004"},
               "themes": ["T1", "T2"], "reason": "r"}]
    out = merge(themes, groups, lambda q: {**q, "at": ["U02#9"]})
    assert list(out) == ["T1", "T3"]
    t = out["T1"]
    assert t["question"]["statement"] == "big" and [p["id"] for p in t["parts"]] == ["T1", "T2"]
    u03 = next(m for m in t["members"] if m["unit"] == "U03")
    assert u03["claims"] == ["U03/C001", "U03/C002"] and u03["part"] == "p2；p3"
    assert [m["unit"] for m in t["members"]] == ["U02", "U03", "U04"]


def test_check_merge_rejects_reuse_and_foreign_ref():
    import pytest
    from backend.pipeline.series_theme import check_merge
    themes = {t: {"members": [{"unit": u} for u in us]} for t, us in
              {"T1": ["U02", "U03"], "T2": ["U03", "U04"], "T3": ["U08", "U09"]}.items()}
    q = {"statement": "big", "source": "unit_question", "ref": "U02/Q004"}
    questions = {"U02/Q004": {"unit": "U02"}, "U09/Q001": {"unit": "U09"}}
    check_merge({"groups": [{"question": q, "themes": ["T1", "T2"], "reason": "r"}]}, themes, {}, questions)
    with pytest.raises(ValueError):
        check_merge({"groups": [{"question": q, "themes": ["T1", "T2"], "reason": "r"},
                                {"question": q, "themes": ["T2", "T3"], "reason": "r"}]}, themes, {}, questions)
    with pytest.raises(ValueError):
        check_merge({"groups": [{"question": {**q, "ref": "U09/Q001"}, "themes": ["T1", "T2"], "reason": "r"}]},
                    themes, {}, questions)


def test_consecutive_units():
    from backend.pipeline.series_theme import consecutive
    order = ["U05", "U06", "U07", "U08", "U09"]
    assert consecutive(["U07", "U06"], order)
    assert consecutive(["U07", "U08", "U09"], order)
    assert not consecutive(["U05", "U07"], order)


def test_run_drops_a_theme_that_is_one_story_across_a_unit_cut(tmp_path, monkeypatch):
    series = _series(tmp_path / "s")
    replies = {"themes": _themes(),
               "split": {"items": [{"theme": "T1", "verdict": "one_story", "detail": "同一個故事"}]}}
    monkeypatch.setattr(st, "_step", lambda root, name, ports, content, schema, prompt, check, unchanged:
                        (check(replies[name]), replies[name])[1])
    st.run(series, tmp_path / "out", SimpleNamespace(identity={"gpt": "x"}))
    result = json.loads((tmp_path / "out" / "themes.json").read_text())
    assert result["themes"] == [] and result["dropped_one_story"][0]["units"] == ["U01", "U02"]
    assert result["units_without_theme"] == ["U01", "U02", "U03"]


def test_theme_question_takes_parts_from_the_theme():
    from backend.pipeline.series_argument import theme_question
    theme = {"question": {"statement": "big", "source": "unit_question", "ref": "U10/N1", "at": ["U10#3"]},
             "parts": [{"question": {"statement": "a"}}, {"question": {"statement": "b"}}]}
    q, s = theme_question(theme, {"U10#3": {"text": "x"}, "U01#1": {"text": "y"}})
    assert q["statement"] == "big" and q["at"] == ["U10#3"] and q["existing_claim"] == ""
    assert q["parts"] == [{"id": "P1", "statement": "a"}, {"id": "P2", "statement": "b"}]
    assert list(s) == ["U10#3"]
    q, _ = theme_question({**theme, "parts": []}, {"U10#3": {"text": "x"}})
    assert q["parts"] == [{"id": "P1", "statement": "big"}]
