import hashlib
import json

import pytest

from backend.pipeline import series_argument_load as sal

S = "s1"


class FakeStore(sal.Store):
    def __init__(self, units, claims, fragments, docs):
        self.units, self.claims, self.fragments, self.docs = units, claims, fragments, docs

    def unit_change_set(self, series_id, unit_id):
        return self.units.get(unit_id)

    def objects(self, collection, ids):
        rows = self.claims if collection == "claims" else self.docs
        return {i: rows[i] for i in ids if i in rows}

    def fragment(self, prefix, source_id, paragraph):
        return self.fragments.get((prefix, source_id, paragraph))

    def series_holder(self, series_id):
        return None


def _claim(cid):
    return {"claim_id": cid, "statement": cid, "source_fragment_ids": ["F1"], "review_status": "candidate"}


def _setup(tmp_path):
    data = {
        "version": sal.VERSION, "unit_sha256": {"U01": "a" * 64, "U02": "b" * 64},
        "question": {"statement": "Q?", "at": ["U01#1"], "existing_claim": "", "parts": []},
        "series_claims": {"A1": {"kind": "answer", "existing_claim": "U02/C001", "statement": "A", "at": ["U02#1"]}},
        "edges": [
            {"from_id": "A1", "to_id": "Q", "relation": "answers", "reason": "r", "at": ["U02#1"], "attribution": "editorial"},
            {"from_id": "U01/C003", "to_id": "A1", "relation": "supports", "reason": "r2", "at": ["U01#1"], "attribution": "explicit"},
        ],
        "sentences": {"U01#1": {"unit": "U01", "source_id": "L1", "paragraph": "S0001"},
                      "U02#1": {"unit": "U02", "source_id": "L1", "paragraph": "S0002"}},
    }
    path = tmp_path / "series-argument.json"
    path.write_text(json.dumps(data))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    verify = {"series_argument_sha256_after": sha, "all": [
        {"from": "A1", "to": "Q", "final": {"verdict": "holds", "detail": "d"}, "judge": "gpt"},
        {"from": "U01/C003", "to": "A1", "final": {"verdict": "holds", "detail": "d"}, "judge": "gpt"}]}
    (tmp_path / "series-verify.json").write_text(json.dumps(verify))
    frag = lambda u, p: {"fragment_id": f"UA-{S}-{u}-FR-1-{p}", "source_id": "L1", "paragraph_key": p,
                         "verbatim_excerpt": "x", "source_sha256": "h", "anchor_state": "resolved",
                         "review_status": "candidate", "revision": 1}
    store = FakeStore(
        units={"U01": f"unit-argument-{S}-U01-" + "a" * 12, "U02": f"unit-argument-{S}-U02-" + "b" * 12},
        claims={f"UA-{S}-U02-C001": _claim(f"UA-{S}-U02-C001"), f"UA-{S}-U01-C003": _claim(f"UA-{S}-U01-C003")},
        fragments={(f"UA-{S}-U01-FR-", "L1", "S0001"): frag("U01", "S0001"),
                   (f"UA-{S}-U02-FR-", "L1", "S0002"): frag("U02", "S0002")},
        docs={"L1": {"source_id": "L1", "source_type": "sermon_transcript", "source_sha256": "h",
                     "source_body_sha256": "h", "locator_space": "spoken_body_v1", "review_status": "candidate", "revision": 3}},
    )
    return data, store


def test_dry_run_writes_only_series_rows(tmp_path):
    _, store = _setup(tmp_path)
    res = sal.load_series(None, tmp_path, series_id=S, dry_run=True, store=store)
    assert res["counts"] == {"questions": 1, "knowledge_relations": 1, "claim_relations": 1}


def test_edges_point_at_stored_unit_claims(tmp_path):
    data, store = _setup(tmp_path)
    verify = json.loads((tmp_path / "series-verify.json").read_text())
    pkg = sal.build_package(data, verify, store, series_id=S)
    (cr,) = pkg["claim_relations"]
    assert (cr["from_id"], cr["to_id"]) == (f"UA-{S}-U01-C003", f"UA-{S}-U02-C001")
    assert cr["series_check"]["verdict"] == "holds" and cr["attribution"] == "explicit"
    assert pkg["questions"][0]["answer_claim_ids"] == [f"UA-{S}-U02-C001"]
    assert pkg["claims"] == []


def test_refuses_a_unit_reloaded_since_generation(tmp_path):
    _, store = _setup(tmp_path)
    store.units["U02"] = f"unit-argument-{S}-U02-" + "c" * 12
    with pytest.raises(ValueError, match="not the version"):
        sal.load_series(None, tmp_path, series_id=S, dry_run=True, store=store)


def test_refuses_verification_of_another_version(tmp_path):
    _, store = _setup(tmp_path)
    v = json.loads((tmp_path / "series-verify.json").read_text())
    v["series_argument_sha256_after"] = "0" * 64
    (tmp_path / "series-verify.json").write_text(json.dumps(v))
    with pytest.raises(ValueError, match="different series-argument"):
        sal.load_series(None, tmp_path, series_id=S, dry_run=True, store=store)


def test_refuses_a_missing_unit_claim(tmp_path):
    _, store = _setup(tmp_path)
    del store.claims[f"UA-{S}-U01-C003"]
    with pytest.raises(ValueError, match="not in the store"):
        sal.load_series(None, tmp_path, series_id=S, dry_run=True, store=store)


def test_supports_a_new_cross_unit_claim(tmp_path):
    data, store = _setup(tmp_path)
    data["series_claims"]["A1"]["existing_claim"] = ""
    verify = json.loads((tmp_path / "series-verify.json").read_text())
    pkg = sal.build_package(data, verify, store, series_id=S)
    assert len(pkg["claims"]) == 1
    assert pkg["claims"][0]["claim_id"] == f"SA-{S}-A1"
    assert pkg["claims"][0]["claim_type"] == "series_claim"
    assert pkg["claims"][0]["source_fragment_ids"]


def test_series_places_for_the_unit_page(tmp_path):
    import hashlib as _h
    from backend.pipeline.series_unit_reader import series_places
    (tmp_path / "units" / "U01").mkdir(parents=True)
    unit = tmp_path / "units" / "U01" / "unit-argument.json"
    unit.write_text("{}")
    data = {
        "unit_sha256": {"U01": _h.sha256(b"{}").hexdigest()},
        "question": {"statement": "Q?"},
        "series_claims": {"R1": {"kind": "refutation", "existing_claim": "U01/C001", "statement": "R"},
                          "A1": {"kind": "answer", "existing_claim": "U02/C001", "statement": "A"}},
        "edges": [{"from_id": "R1", "to_id": "A1", "relation": "supports", "reason": "r", "attribution": "explicit"},
                  {"from_id": "U01/C002", "to_id": "R1", "relation": "supports", "reason": "r2", "attribution": "editorial"}],
        "unit_claim_places": [{"id": "U01/C001", "stays": "", "to": "R1", "reason": "x"},
                              {"id": "U01/C003", "stays": "reading_method", "to": "", "reason": "方法"}],
    }
    (tmp_path / "series-argument.json").write_text(json.dumps(data))
    got = series_places(tmp_path, "U01")
    assert got["current"] is True
    c = got["claims"]
    assert c["C001"]["series_node"]["id"] == "R1" and c["C001"]["links"][0]["to"] == "A1" and c["C001"]["stays"] is None
    assert c["C002"]["links"][0]["to"] == "R1"
    assert c["C003"]["stays"] == "讀經方法" and c["C003"]["links"] == []
    unit.write_text('{"changed": 1}')
    assert series_places(tmp_path, "U01")["current"] is False


def test_theme_argument_has_its_own_namespace_and_key():
    from backend.pipeline import series_argument_load as sal
    assert sal.namespace("s9") == "SA-s9" and sal.series_key("s9") == "series/s9"
    assert sal.namespace("s9", "T2") == "ST-s9-T2" and sal.series_key("s9", "T2") == "series/s9/theme/T2"
