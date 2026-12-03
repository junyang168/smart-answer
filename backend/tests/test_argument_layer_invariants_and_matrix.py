"""Layer 1 (Corpus & Provenance Invariants) and Layer 2 (Open-Input Matrix) tests."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.pipeline import argument_review
from backend.pipeline.argument_layer_search import (
    ArgumentLayerSearchEngine,
    extract_scripture_ranges,
)

MATRIX_PATH = Path(__file__).resolve().parent / "fixtures" / "wkp862_open_input_matrix_v1.json"


def _connect_v2():
    try:
        return argument_review.connect()
    except Exception:
        pytest.skip("smart_answer_knowledge_v2 not reachable")


def test_layer1_corpus_provenance_and_edge_invariants():
    """Verify all loaded units in smart_answer_knowledge_v2 satisfy provenance & edge invariants."""
    with _connect_v2() as conn:
        # 1. Every active edge in objects must exist in wang_knowledge.edges
        obj_edge_cnt = conn.execute(
            """
            SELECT count(*) FROM wang_knowledge.objects
             WHERE retired_at IS NULL AND collection IN ('claim_relations', 'knowledge_relations')
            """
        ).fetchone()[0]
        tbl_edge_cnt = conn.execute(
            "SELECT count(*) FROM wang_knowledge.edges WHERE retired_at IS NULL"
        ).fetchone()[0]
        assert int(tbl_edge_cnt) == int(obj_edge_cnt) > 0

        # 2. No dangling edge endpoints
        dangling = conn.execute(
            """
            SELECT count(*) FROM wang_knowledge.edges e
             WHERE e.retired_at IS NULL
               AND (
                   NOT EXISTS (SELECT 1 FROM wang_knowledge.objects o WHERE o.object_id = e.from_id AND o.retired_at IS NULL)
                   OR NOT EXISTS (SELECT 1 FROM wang_knowledge.objects o WHERE o.object_id = e.to_id AND o.retired_at IS NULL)
               )
            """
        ).fetchone()[0]
        assert int(dangling) == 0

        # 3. Every unit's primary_passage / secondary_passages in change_sets must parse cleanly when present
        cs_rows = conn.execute(
            """
            SELECT metadata
              FROM wang_knowledge.change_sets
             WHERE source_kind = 'unit_argument_v1' AND status = 'applied'
            """
        ).fetchall()
        assert len(cs_rows) > 0
        for (meta,) in cs_rows:
            prim = (meta or {}).get("primary_passage")
            if prim and any(ch.isdigit() or ch in "一二三四五六七八九十:" for ch in prim):
                assert extract_scripture_ranges(prim, strict_single_char=False), f"unparsed primary_passage: {prim!r}"

        # 4. Every semantic node's source_fragment_ids must match its at-sentences' paragraphs
        mismatch_count = 0
        for (meta,) in cs_rows:
            m = dict(meta or {})
            sid = str(m.get("series_id") or "")
            uid = str(m.get("unit_id") or "")
            sentences = m.get("sentences") or []
            if not sid or not uid or not sentences:
                continue
            ns = f"UA-{sid}-{uid}"
            sources = m.get("sources") or []
            src_idx = {str(s["source_id"]): i for i, s in enumerate(sources, start=1)}
            s_by_id = {str(s["sentence_id"]): s for s in sentences}
            s_by_idx = {str(i): s for i, s in enumerate(sentences, start=1)}

            nodes = conn.execute(
                """
                SELECT object_id, payload
                  FROM wang_knowledge.objects
                 WHERE retired_at IS NULL
                   AND collection IN ('claims', 'questions', 'evidence_steps', 'observations', 'position_nodes')
                   AND object_id LIKE %s
                """,
                (f"{ns}-%",),
            ).fetchall()
            for oid, payload in nodes:
                at_list = (payload or {}).get("at") or []
                expected_frags: list[str] = []
                for raw_sid in at_list:
                    ks = str(raw_sid)
                    sent = s_by_id.get(ks) or s_by_idx.get(ks)
                    if not sent:
                        continue
                    sidx = src_idx.get(str(sent.get("source_id") or ""), 0)
                    para = str(sent.get("paragraph") or "P0")
                    fid = f"{ns}-FR-{sidx}-{para}"
                    if fid not in expected_frags:
                        expected_frags.append(fid)
                if expected_frags:
                    actual_frags = list((payload or {}).get("source_fragment_ids") or [])
                    if actual_frags != expected_frags:
                        mismatch_count += 1
        assert mismatch_count == 0, f"found {mismatch_count} nodes with mismatched source_fragment_ids"

        # 5. Public scope permission isolation: zero candidate/internal leaks
        pub_engine = ArgumentLayerSearchEngine.from_connection(conn, access_scope="public")
        assert len(pub_engine.nodes) == 0
        pub_bundle = pub_engine.build_evidence_bundle("太 11:12")
        assert pub_bundle["answer_status"] == "insufficient_evidence"
        assert pub_bundle["units"] == []


def evaluate_open_input_matrix(engine: ArgumentLayerSearchEngine) -> dict:
    """Run all Layer 2 open-input matrix cases and return a structured report."""
    matrix = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    cases = matrix["cases"]
    passed = 0
    failures = []
    for c in cases:
        bundle = engine.build_evidence_bundle(c["query"])
        got_status = bundle["answer_status"]
        got_units = [u["unit_key"] for u in bundle["units"]]
        status_ok = got_status in c["expected_statuses"]
        exp_units = c.get("expected_any_units") or []
        unit_ok = True if not exp_units else any(u in got_units for u in exp_units)
        role_ok = True
        if "expected_top_role" in c:
            role_ok = bool(bundle["units"] and bundle["units"][0]["passage_match_role"] == c["expected_top_role"])
        if status_ok and unit_ok and role_ok:
            passed += 1
        else:
            failures.append(
                {
                    "id": c["id"],
                    "category": c["category"],
                    "query": c["query"],
                    "expected_statuses": c["expected_statuses"],
                    "got_status": got_status,
                    "status_reason": bundle["status_reason"],
                    "expected_any_units": exp_units,
                    "got_units": [(u["unit_key"], u["passage_match_role"]) for u in bundle["units"]],
                }
            )
    return {
        "total": len(cases),
        "passed": passed,
        "pass_rate": round(passed / len(cases), 4) if cases else 1.0,
        "failures": failures,
    }


def test_layer2_open_input_matrix():
    with _connect_v2() as conn:
        engine = ArgumentLayerSearchEngine.from_connection(conn, access_scope="internal")
    report = evaluate_open_input_matrix(engine)
    assert report["failures"] == [], json.dumps(report, ensure_ascii=False, indent=2)
