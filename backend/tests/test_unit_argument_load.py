"""Tests for backend.pipeline.unit_argument_load."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from backend.api.canonical_repository.postgres_store import normalize_package
from backend.pipeline import unit_argument_load as U
from backend.pipeline.knowledge_package_merge import validate_merged_package


def _write_json(path: Path, data: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sample_unit_data() -> dict:
    return {
        "version": "unit_argument_candidate_v1",
        "status": "candidate",
        "unit_plan_sha256": "plan-sha-001",
        "sources": [
            {
                "source_id": "2016 NYSC Lecture 4",
                "file_sha256": "file-sha-1",
                "body_sha256": "body-sha-1",
                "ranges": [{"first": "S0019", "last": "S0020"}],
            },
            {
                "source_id": "2016 NYSC Lecture 5",
                "file_sha256": "file-sha-2",
                "body_sha256": "body-sha-2",
                "ranges": [{"first": "S0001", "last": "S0002"}],
            },
        ],
        "sentences": [
            {"source_id": "2016 NYSC Lecture 4", "paragraph": "S0019", "sentence_id": 1, "text": "Sentence one."},
            {"source_id": "2016 NYSC Lecture 5", "paragraph": "S0001", "sentence_id": 2, "text": "Sentence two."},
        ],
        "claims": {
            "C001": {
                "statement": "Main claim one",
                "claim_kind": "interpretive_judgment",
                "attribution": "professor",
                "scripture_refs": ["太16:24"],
                "topic_terms": ["捨己"],
                "at": [1],
                "source_id": "2016 NYSC Lecture 4",
            },
            "C002": {
                "statement": "Main claim two",
                "claim_kind": "interpretive_judgment",
                "attribution": "professor",
                "at": [2],
                "source_id": "2016 NYSC Lecture 5",
            },
        },
        "nodes": {
            "N1": {"kind": "evidence", "statement": "Evidence one", "at": [1]},
            "N2": {"kind": "position", "statement": "Wrong position", "at": [1]},
            "N3": {"kind": "observation", "statement": "Text observation", "at": [2]},
            "Q001": {"kind": "question", "statement": "What does self-denial mean?", "at": [1]},
        },
        "edges": [
            {"from_id": "N1", "to_id": "C001", "relation": "supports", "reason": "Direct scripture support"},
            {"from_id": "C001", "to_id": "Q001", "relation": "answers", "reason": "Defines self-denial"},
            {"from_id": "C001", "to_id": "N2", "relation": "refutes", "reason": "Rejects wrong view"},
            {"from_id": "C002", "to_id": "C001", "relation": "contextualizes", "reason": "Next lecture context"},
            {"from_id": "N3", "to_id": "N1", "relation": "illustrates", "reason": "Observation illustrates"},
        ],
        "question_states": [{"question_id": "Q001", "state": "answered", "remaining": ""}],
    }


def _stage_unit(tmp_path: Path, *, verdict: str = "approved", stale_attr: bool = False, changed: int = 0) -> tuple[Path, Path]:
    series_id = "2014-nysc-matthew-4"
    unit_id = "U04"
    unit_dir = tmp_path / "unit_argument_series" / series_id / "units" / unit_id
    _write_json(unit_dir / "unit-argument.json", _sample_unit_data())
    _write_json(
        unit_dir / "fidelity_summary.json",
        {"total_nodes": 5, "faithful": 5 - changed, "changed": changed, "added": 0, "findings": []},
    )
    diff_sha = _write_json(unit_dir / "roundtrip_diff.json", {"summary_metrics": {}, "core_argument_omissions": []})
    _write_json(
        unit_dir / "roundtrip_attribution.json",
        {"diff_sha256": "wrong-sha" if stale_attr else diff_sha, "attributions": []},
    )
    if verdict:
        _write_json(
            tmp_path / "argument_layer" / "series-unit-rulings.json",
            [{"series_id": series_id, "unit_id": unit_id, "verdict": verdict, "note": "ok"}],
        )
    return unit_dir, tmp_path


def test_unit_argument_to_package_multi_lecture_validates():
    pkg = U.unit_argument_to_package(_sample_unit_data(), series_id="2014-nysc-matthew-4", unit_id="U04")
    validate_merged_package(pkg, native_relations=True)
    records = normalize_package(pkg)
    assert len(records["source_documents"]) == 2
    assert len(records["claims"]) == 2
    assert len(records["evidence_steps"]) == 1
    assert len(records["position_nodes"]) == 1
    assert len(records["observations"]) == 1
    assert len(records["questions"]) == 1
    assert len(records["claim_relations"]) == 1
    assert len(records["knowledge_relations"]) == 4


def test_positional_at_index_resolves_paragraph_fragment_with_hash_sentence_ids():
    data = _sample_unit_data()
    data["sentences"] = [
        {"source_id": "2016 NYSC Lecture 4", "paragraph": "S0013", "sentence_id": "S0013#250", "text": "Unrelated epilepsy intro."},
        {"source_id": "2016 NYSC Lecture 4", "paragraph": "S0015", "sentence_id": "S0015#330", "text": "Righteousness means good relation with God."},
    ]
    data["claims"]["C001"]["at"] = [2]
    data["claims"]["C002"]["at"] = [1]
    data["claims"]["C002"]["source_id"] = "2016 NYSC Lecture 4"
    pkg = U.unit_argument_to_package(data, series_id="2016-nysc-matthew-5", unit_id="U11")
    claims_by_id = {c["unit_node_id"]: c for c in pkg["claims"]}
    assert claims_by_id["C001"]["source_fragment_ids"] == ["UA-2016-nysc-matthew-5-U11-FR-1-S0015"]
    assert claims_by_id["C002"]["source_fragment_ids"] == ["UA-2016-nysc-matthew-5-U11-FR-1-S0013"]


def test_dry_run_and_gates(tmp_path: Path):
    unit_dir, data_dir = _stage_unit(tmp_path, verdict="approved")
    res = U.load_unit(None, unit_dir, series_id="2014-nysc-matthew-4", unit_id="U04", data_base_dir=data_dir, dry_run=True)
    assert res["dry_run"] is True
    assert res["counts"]["source_documents"] == 2

    unit_dir_bad_ruling, data_dir_bad = _stage_unit(tmp_path / "r1", verdict="needs_revision")
    with pytest.raises(ValueError, match="not approved"):
        U.verify_unit_gates(unit_dir_bad_ruling, series_id="2014-nysc-matthew-4", unit_id="U04", data_base_dir=data_dir_bad, allow_unapproved=False)

    unit_dir_bad_fid, data_dir_fid = _stage_unit(tmp_path / "r2", verdict="approved", changed=1)
    with pytest.raises(ValueError, match="unresolved fidelity"):
        U.verify_unit_gates(unit_dir_bad_fid, series_id="2014-nysc-matthew-4", unit_id="U04", data_base_dir=data_dir_fid, allow_unapproved=False)

    unit_dir_bad_attr, data_dir_attr = _stage_unit(tmp_path / "r3", verdict="approved", stale_attr=True)
    with pytest.raises(ValueError, match="stale roundtrip_attribution"):
        U.verify_unit_gates(unit_dir_bad_attr, series_id="2014-nysc-matthew-4", unit_id="U04", data_base_dir=data_dir_attr, allow_unapproved=False)


def test_allow_unapproved_loads_as_candidate(tmp_path: Path):
    unit_dir, data_dir = _stage_unit(tmp_path, verdict="", stale_attr=True, changed=1)
    res = U.load_unit(
        None,
        unit_dir,
        series_id="2014-nysc-matthew-4",
        unit_id="U04",
        data_base_dir=data_dir,
        dry_run=True,
        allow_unapproved=True,
    )
    assert res["dry_run"] is True
    assert res["gates"]["approved"] is False


def test_load_unit_into_temp_postgres_and_replace(tmp_path: Path):
    psycopg = pytest.importorskip("psycopg")
    from backend.api.canonical_repository.postgres_store import PostgresKnowledgeStore
    from backend.pipeline.argument_review import database_url

    base = database_url().rsplit("/", 1)[0]
    db_name = "unit_argument_load_test_845"
    try:
        with psycopg.connect(base + "/postgres", autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {db_name}")
            admin.execute(f"CREATE DATABASE {db_name}")
    except psycopg.Error:
        pytest.skip("no local Postgres to create a throwaway database")

    try:
        PostgresKnowledgeStore(base + "/" + db_name).migrate()
        with psycopg.connect(base + "/" + db_name) as conn:
            unit_dir, data_dir = _stage_unit(tmp_path, verdict="approved")
            _write_json(
                data_dir / "unit_argument_series" / "2014-nysc-matthew-4" / "segmentation.json",
                {"units": [{"unit_id": "U04", "title": "捨己與背十字架", "passage": "太16:24–25；路9:23"}]},
            )
            first = U.load_unit(conn, unit_dir, series_id="2014-nysc-matthew-4", unit_id="U04", data_base_dir=data_dir)
            assert first["read_back"] == "matches"
            assert first["stored_edges"] == 5
            assert U.unit_holder(conn, "2014-nysc-matthew-4", "U04") == first["change_set_id"]
            edge_cnt = conn.execute("SELECT count(*) FROM wang_knowledge.edges WHERE retired_at IS NULL").fetchone()[0]
            assert edge_cnt == 5
            cs_meta = conn.execute(
                "SELECT metadata FROM wang_knowledge.change_sets WHERE change_set_id = %s",
                (first["change_set_id"],),
            ).fetchone()[0]
            assert cs_meta["unit_title"] == "捨己與背十字架"
            assert cs_meta["primary_passage"] == "太16:24–25"
            assert cs_meta["secondary_passages"] == ["路9:23"]

            # Re-loading without replaces= must fail.
            with pytest.raises(ValueError, match="pass replaces="):
                U.load_unit(conn, unit_dir, series_id="2014-nysc-matthew-4", unit_id="U04", data_base_dir=data_dir)

            # Update unit-argument.json and replace, including changing a node's kind/collection (N1: evidence -> position).
            updated = _sample_unit_data()
            updated["claims"]["C001"]["statement"] = "Updated main claim one"
            updated["nodes"]["N1"]["kind"] = "position"
            _write_json(unit_dir / "unit-argument.json", updated)
            second = U.load_unit(
                conn,
                unit_dir,
                series_id="2014-nysc-matthew-4",
                unit_id="U04",
                data_base_dir=data_dir,
                replaces=first["change_set_id"],
            )
            assert second["read_back"] == "matches"
            assert second["retired"].get("evidence_steps", 0) >= 1
            assert U.unit_holder(conn, "2014-nysc-matthew-4", "U04") == second["change_set_id"]
    finally:
        with psycopg.connect(base + "/postgres", autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {db_name}")


def _slide(event_id: str, paragraph_id: str, markdown: str | None = None) -> dict:
    import base64
    payload = markdown.encode() if markdown else b"\x89PNG\r\n\x1a\nfake"
    sha = hashlib.sha256(payload).hexdigest()
    slide = dict(item="L4", event_id=event_id, locator=f"slide:{event_id}", asset_id="a" + sha[:20],
                 time_ms=1000, capture_ms=1200, paragraph_bindings=[{"paragraph_id": paragraph_id, "text_sha256": "t"}],
                 input_form="reviewed_markdown" if markdown else "original_png",
                 material_sha256="m" + sha[1:], payload_sha256=sha)
    slide.update({"markdown": markdown} if markdown else {"png_base64": base64.b64encode(payload).decode()})
    return slide


def _slide_unit(*, source_id_on_slides: bool = True) -> dict:
    data = _sample_unit_data()
    lec = "2016 NYSC Lecture 4"
    data["sources"][0]["native_slide_version"] = "editor-v1"
    data["sentences"] += [
        {"source_id": lec, "paragraph": "S0019", "paragraph_id": "19", "time": 300.0, "sentence_id": "S0019/slide:c-1",
         "text": "太11:16", "visual_locator": "slide:c-1", "native_slide": True, "modality": "visual"},
        {"source_id": lec, "paragraph": "S0019", "paragraph_id": "19", "time": 300.0, "sentence_id": "S0019/slide:c-2",
         "text": "[投影片]", "visual_locator": "slide:c-2", "native_slide": True, "modality": "visual"},
    ]
    data["native_slide_sources"] = [_slide("c-1", "19", "太11:16 這世代"), _slide("c-2", "19")]
    if source_id_on_slides:
        for s in data["native_slide_sources"]:
            s["source_id"] = lec
    data["nodes"]["N4"] = {"kind": "evidence", "statement": "Slide lists 太11:16", "at": [1, 3]}
    data["nodes"]["N5"] = {"kind": "evidence", "statement": "Diagram pairs", "at": [4]}
    data["edges"] += [
        {"from_id": "N4", "to_id": "C001", "relation": "supports", "reason": "Slide verse", "at": [3]},
        {"from_id": "N4", "to_id": "C001", "relation": "supports", "reason": "Spoken words", "at": [1]},
        {"from_id": "N4", "to_id": "C001", "relation": "supports", "reason": "Spoken words", "at": [1]},
    ]
    return data


def test_native_slides_become_visual_fragments_cited_by_evidence():
    for with_source_id in (True, False):
        pkg = U.unit_argument_to_package(_slide_unit(source_id_on_slides=with_source_id),
                                         series_id="2021-nysc-matthew-8", unit_id="U09")
        frags = {f["visual_event_id"]: f for f in pkg["source_fragments"] if f.get("visual_event_id")}
        assert frags["c-1"]["verbatim_excerpt"] == "太11:16 這世代"
        assert frags["c-1"]["visual_input_form"] == "reviewed_markdown"
        assert frags["c-2"]["verbatim_excerpt"] == "" and frags["c-2"]["visual_asset_id"]
        assert frags["c-2"]["source_segment_index"] == "19" and frags["c-2"]["visual_native_version"] == "editor-v1"
        step = next(e for e in pkg["evidence_steps"] if e["unit_node_id"] == "N4")
        assert frags["c-1"]["fragment_id"] in step["source_fragment_ids"]  # spoken and slide together
        assert len(step["source_fragment_ids"]) == 2
        normalize_package(pkg)


def test_edges_with_different_reasons_or_sources_are_all_kept():
    pkg = U.unit_argument_to_package(_slide_unit(), series_id="2021-nysc-matthew-8", unit_id="U09")
    [edge] = [r for r in pkg["knowledge_relations"] if r["unit_from_id"] == "N4"]  # one relation per pair and type
    assert [r["reason"] for r in edge["reasons"]] == ["Slide verse", "Spoken words"]  # exact duplicate dropped
    assert edge["reasons"][0]["source_fragment_ids"][0].endswith("slide:c-1")
    assert len(edge["source_fragment_ids"]) == 2
    [single] = [r for r in pkg["knowledge_relations"] if r["unit_from_id"] == "N1"]
    assert "reasons" not in single


@pytest.mark.parametrize("break_it, message", [
    (lambda d: d["native_slide_sources"].pop(0), "not in this unit's frozen slide list"),
    (lambda d: d["native_slide_sources"][0].update(markdown="太11:16 改過"), "Markdown changed"),
    (lambda d: d["native_slide_sources"][1].update(png_base64="AAAA"), "PNG changed"),
    (lambda d: d["native_slide_sources"][0].update(paragraph_bindings=[{"paragraph_id": "20"}]), "not bound"),
])
def test_native_slide_fragments_fail_closed(break_it, message):
    data = _slide_unit()
    break_it(data)
    with pytest.raises(ValueError, match=message):
        U.unit_argument_to_package(data, series_id="2021-nysc-matthew-8", unit_id="U09")


def test_same_event_id_in_two_lectures_stays_two_fragments():
    data = _slide_unit()
    other = "2016 NYSC Lecture 5"
    data["sentences"].append({"source_id": other, "paragraph": "S0001", "paragraph_id": "19", "time": 60.0,
                              "sentence_id": "S0001/slide:c-1", "text": "x", "visual_locator": "slide:c-1",
                              "native_slide": True, "modality": "visual"})
    data["native_slide_sources"].append(dict(_slide("c-1", "19", "另一講"), source_id=other))
    pkg = U.unit_argument_to_package(data, series_id="2021-nysc-matthew-8", unit_id="U09")
    texts = sorted(f["verbatim_excerpt"] for f in pkg["source_fragments"] if f.get("visual_event_id") == "c-1")
    assert texts == ["另一講", "太11:16 這世代"]


def test_two_units_of_one_lecture_keep_their_own_slides_in_postgres(tmp_path: Path):
    psycopg = pytest.importorskip("psycopg")
    from backend.api.canonical_repository.postgres_store import PostgresKnowledgeStore
    from backend.pipeline.argument_review import database_url

    base = database_url().rsplit("/", 1)[0]
    db_name = "unit_argument_load_test_889"
    try:
        with psycopg.connect(base + "/postgres", autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {db_name}")
            admin.execute(f"CREATE DATABASE {db_name}")
    except psycopg.Error:
        pytest.skip("no local Postgres to create a throwaway database")
    try:
        PostgresKnowledgeStore(base + "/" + db_name).migrate()
        series = "2021-nysc-matthew-8"
        first, second = _slide_unit(), _slide_unit()
        second["native_slide_sources"][0]["markdown"] = "太12:41 第二單元"
        second["native_slide_sources"][0]["payload_sha256"] = hashlib.sha256("太12:41 第二單元".encode()).hexdigest()
        with psycopg.connect(base + "/" + db_name) as conn:
            for unit_id, data in (("U01", first), ("U02", second)):
                unit_dir = tmp_path / unit_id
                _write_json(unit_dir / "unit-argument.json", data)
                assert U.load_unit(conn, unit_dir, series_id=series, unit_id=unit_id,
                                   data_base_dir=tmp_path)["read_back"] == "matches"
            rows = dict(conn.execute(
                "SELECT object_id, payload->>'verbatim_excerpt' FROM wang_knowledge.objects "
                "WHERE collection='source_fragments' AND payload->>'visual_event_id'='c-1'").fetchall())
        assert rows == {f"UA-{series}-U01-FR-1-slide:c-1": "太11:16 這世代",
                        f"UA-{series}-U02-FR-1-slide:c-1": "太12:41 第二單元"}
    finally:
        with psycopg.connect(base + "/postgres", autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {db_name}")


def test_sync_unit_is_idempotent_and_replaces_without_duplicates(tmp_path, monkeypatch):
    unit_dir = tmp_path / "U02"
    _write_json(unit_dir / "unit-argument.json", {"version": "unit_argument_candidate_v1", "nodes": {"C1": {}}})
    sha_v1 = U.file_sha256(unit_dir / "unit-argument.json")

    state = {"holders": []}
    load_calls = []

    monkeypatch.setattr(U, "_active_unit_holders", lambda conn, s, u: list(state["holders"]))

    def fake_load(conn, udir, *, series_id, unit_id, replaces=None, **kwargs):
        sha = U.file_sha256(Path(udir) / "unit-argument.json")
        cs_id = f"unit-argument-{series_id}-{unit_id}-{sha[:12]}"
        load_calls.append((cs_id, replaces))
        state["holders"] = [(cs_id, sha)]
        return {"change_set_id": cs_id, "read_back": "matches"}

    monkeypatch.setattr(U, "load_unit", fake_load)

    # 1. First sync loads the unit
    r1 = U.sync_unit(object(), unit_dir, series_id="2012-nysc-matthew-3", unit_id="U02", data_base_dir=tmp_path)
    assert r1["status"] == "loaded"
    assert load_calls == [(f"unit-argument-2012-nysc-matthew-3-U02-{sha_v1[:12]}", None)]

    # 2. Second identical sync is a no-op (unchanged, no duplicate write)
    r2 = U.sync_unit(object(), unit_dir, series_id="2012-nysc-matthew-3", unit_id="U02", data_base_dir=tmp_path)
    assert r2["status"] == "unchanged"
    assert len(load_calls) == 1

    # 3. Updated unit-argument.json replaces the active holder cleanly
    _write_json(unit_dir / "unit-argument.json", {"version": "unit_argument_candidate_v1", "nodes": {"C1": {}, "N1": {}}})
    sha_v2 = U.file_sha256(unit_dir / "unit-argument.json")
    r3 = U.sync_unit(object(), unit_dir, series_id="2012-nysc-matthew-3", unit_id="U02", data_base_dir=tmp_path)
    assert r3["status"] == "replaced"
    assert r3["replaced"] == f"unit-argument-2012-nysc-matthew-3-U02-{sha_v1[:12]}"
    assert load_calls[-1] == (f"unit-argument-2012-nysc-matthew-3-U02-{sha_v2[:12]}", r3["replaced"])

    # 4. Duplicate active holders fail closed
    state["holders"] = [("cs-a", "aaa"), ("cs-b", "bbb")]
    with pytest.raises(ValueError, match="duplicate active holders"):
        U.sync_unit(object(), unit_dir, series_id="2012-nysc-matthew-3", unit_id="U02", data_base_dir=tmp_path)
