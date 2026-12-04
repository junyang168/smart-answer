"""Unit tests for backend.pipeline.argument_layer_search."""
from __future__ import annotations

from backend.pipeline.argument_layer_search import (
    ArgumentLayerSearchEngine,
    ScriptureRange,
    extract_scripture_ranges,
    normalize_text,
    tokenize_for_bm25,
)


def test_scripture_range_extraction_arabic_and_chinese():
    r1 = extract_scripture_ranges("教授是如何解釋馬太福音 11 章 12 節的？")
    assert r1 == [ScriptureRange("Matt", 11, 12, 11, 12)]

    r2 = extract_scripture_ranges("太十六13–23；林前十二至十四章", strict_single_char=False)
    assert ScriptureRange("Matt", 16, 13, 16, 23) in r2
    assert ScriptureRange("1Cor", 12, 1, 14, 999) in r2

    r3 = extract_scripture_ranges("太11:7–13", strict_single_char=False)
    assert r3[0].overlaps(r1[0])


def test_traditional_simplified_folding_and_cjk_bigrams():
    assert normalize_text("离婚与再婚") == normalize_text("離婚與再婚")
    toks_s = set(tokenize_for_bm25("离婚与再婚"))
    toks_t = set(tokenize_for_bm25("離婚與再婚"))
    assert "離婚" in toks_s and "離婚" in toks_t
    assert "mepote" in tokenize_for_bm25("太 13:15 的 mēpote 應譯或者")
    assert "βιασται" in tokenize_for_bm25("βιασταὶ")
    assert "βιαζεται" in tokenize_for_bm25("βιάζεται")


def test_directed_closure_avoids_sibling_explosion_and_keeps_qualifies_refutes():
    # Build a hub-and-spoke unit:
    # root C001 <-supports- C010 (branch A, unrelated) <-supports- E010
    # root C001 <-supports- C020 (anchor branch B) <-supports- E020 <-illustrates- E021
    # C020 <-qualifies- C021 <-qualifies- C022
    # C020 -refutes-> P020
    # Isolated claim C099 (0 edges)
    ukey = "2014-nysc-matthew-4/U03"
    prefix = "UA-2014-nysc-matthew-4-U03-"
    nodes = {}
    for cid, col, txt in [
        ("C001", "claims", "根主張"),
        ("C010", "claims", "無關兄弟支線主張"),
        ("E010", "evidence_steps", "無關兄弟支線證據"),
        ("C020", "claims", "目標主張"),
        ("E020", "evidence_steps", "目標證據"),
        ("E021", "evidence_steps", "目標例子"),
        ("C021", "claims", "第一層限定"),
        ("C022", "claims", "第二層限定"),
        ("P020", "position_nodes", "反方立場"),
        ("C099", "claims", "孤立主張"),
    ]:
        oid = prefix + cid
        payload = {"source_fragment_ids": [], "at": []}
        if col == "position_nodes":
            payload["title"] = txt
        else:
            payload["statement"] = txt
        nodes[oid] = {
            "object_id": oid,
            "collection": col,
            "unit_key": ukey,
            "review_status": "candidate",
            "visibility": "internal",
            "content_sha256": "0" * 64,
            "payload": payload,
        }

    edges = [
        {"edge_collection": "claim_relations", "edge_id": "E1", "from_id": prefix + "C010", "to_id": prefix + "C001", "relation_type": "supports", "review_status": "candidate", "reason": ""},
        {"edge_collection": "knowledge_relations", "edge_id": "E2", "from_id": prefix + "E010", "to_id": prefix + "C010", "relation_type": "supports", "review_status": "candidate", "reason": ""},
        {"edge_collection": "claim_relations", "edge_id": "E3", "from_id": prefix + "C020", "to_id": prefix + "C001", "relation_type": "supports", "review_status": "candidate", "reason": ""},
        {"edge_collection": "knowledge_relations", "edge_id": "E4", "from_id": prefix + "E020", "to_id": prefix + "C020", "relation_type": "supports", "review_status": "candidate", "reason": ""},
        {"edge_collection": "knowledge_relations", "edge_id": "E5", "from_id": prefix + "E021", "to_id": prefix + "E020", "relation_type": "illustrates", "review_status": "candidate", "reason": ""},
        {"edge_collection": "claim_relations", "edge_id": "E6", "from_id": prefix + "C021", "to_id": prefix + "C020", "relation_type": "qualifies", "review_status": "candidate", "reason": ""},
        {"edge_collection": "claim_relations", "edge_id": "E7", "from_id": prefix + "C022", "to_id": prefix + "C021", "relation_type": "qualifies", "review_status": "candidate", "reason": ""},
        {"edge_collection": "knowledge_relations", "edge_id": "E8", "from_id": prefix + "C020", "to_id": prefix + "P020", "relation_type": "refutes", "review_status": "candidate", "reason": ""},
    ]

    engine = ArgumentLayerSearchEngine(
        units={ukey: {"unit_key": ukey, "primary_passage": "太16:13–23", "secondary_passages": []}},
        nodes=nodes,
        edges=edges,
        fragments={},
        documents={},
    )

    core, _ctx, _sel = engine.directed_closure([prefix + "C020"])
    # Must include C020, upstream root C001, downstream E020+E021, multi-hop qualifies C021+C022, refutes P020
    for expected in ("C020", "C001", "E020", "E021", "C021", "C022", "P020"):
        assert prefix + expected in core
    # Must NOT explode into sibling branch C010 / E010
    assert prefix + "C010" not in core
    assert prefix + "E010" not in core

    # Isolated 0-edge node stays intact
    iso_core, _, _ = engine.directed_closure([prefix + "C099"])
    assert iso_core == {prefix + "C099"}
