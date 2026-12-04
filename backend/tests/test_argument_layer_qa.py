"""Unit tests for Phase C synthesis, D3 verifier, retry, and Extractive Fallback."""
from __future__ import annotations

import json

from backend.pipeline.argument_layer_qa import (
    build_extractive_fallback,
    synthesize_grounded_answer,
    verify_d3_answer,
)


def _sample_bundle(status: str = "answered") -> dict:
    ukey = "2012-nysc-matthew-3/U13"
    prefix = "UA-2012-nysc-matthew-3-U13-"
    return {
        "bundle_id": "AEB-test00000001",
        "bundle_sha256": "a" * 64,
        "query": "教授如何解釋褻瀆聖靈的罪永不得赦免？",
        "access_scope": "internal",
        "answer_status": status,
        "status_reason": "substantive_argument_subgraph_found",
        "units": [
            {
                "unit_key": ukey,
                "unit_title": "褻瀆聖靈的罪",
                "primary_passage": "太12:22–32",
                "secondary_passages": [],
                "passage_match_role": "primary_exegesis",
                "review_status": "candidate",
                "relevance_rank": 1,
                "anchor_node_ids": [prefix + "C001"],
                "core_node_ids": [prefix + "C001", prefix + "C010", prefix + "P001"],
                "context_node_ids": [],
                "claims": [
                    {"object_id": prefix + "C001", "collection": "claims", "role": "core", "text": "褻瀆聖靈的罪永不得赦免，是因為永遠不悔改。"},
                    {"object_id": prefix + "C010", "collection": "claims", "role": "core", "text": "曾經拒絕聖靈，只要現在肯悔改，神仍赦免。"},
                ],
                "questions": [],
                "evidence_steps": [],
                "observations": [],
                "opposed_positions": [
                    {"object_id": prefix + "P001", "collection": "position_nodes", "role": "core", "text": "外方說法：只要曾說過一次反對聖靈的話就永無機會。"},
                ],
                "edges": [
                    {"from_id": prefix + "C010", "to_id": prefix + "C001", "relation_type": "qualifies"},
                    {"from_id": prefix + "C001", "to_id": prefix + "P001", "relation_type": "refutes"},
                ],
                "source_fragments": [],
                "source_documents": [],
            }
        ],
        "overflow_units": [],
    }


def test_d3_verifier_catches_fabricated_id_missing_qualifier_and_opposed_leak():
    bundle = _sample_bundle("answered")
    ukey = bundle["units"][0]["unit_key"]

    # 1. Clean pass
    good = {
        "editorial_guide": "本題命中 1 個單元。",
        "boundary_note": "",
        "unit_cards": [
            {
                "unit_key": ukey,
                "conclusions": [{"text": "永不得赦免是因為永遠不悔改。", "citations": ["C001"]}],
                "evidence": [],
                "qualifiers": [{"text": "現在肯悔改仍蒙赦免。", "citations": ["C010"]}],
                "opposed_positions": [{"text": "教授反駁說過一次就永無機會的說法。", "citations": ["P001"]}],
            }
        ],
    }
    assert verify_d3_answer(bundle, good) == []

    # 2. Fabricated citation + missing qualifier + opposed position leaked into conclusions
    bad = {
        "editorial_guide": "導引",
        "boundary_note": "",
        "unit_cards": [
            {
                "unit_key": ukey,
                "conclusions": [
                    {"text": "說過一次就永無機會。", "citations": ["P001", "C999"]},
                    {"text": "無引用句子。", "citations": []},
                ],
                "evidence": [],
                "qualifiers": [],
                "opposed_positions": [],
            }
        ],
    }
    viols = verify_d3_answer(bundle, bad)
    assert any("C999" in v for v in viols)
    assert any("P001" in v and "cannot be cited in conclusions" in v for v in viols)
    assert any("missing citations" in v for v in viols)
    assert any("omitted mandatory qualifies" in v and "C010" in v for v in viols)


def test_retry_succeeds_and_persistent_failure_triggers_extractive_fallback():
    bundle = _sample_bundle("answered")
    ukey = bundle["units"][0]["unit_key"]

    # Attempt 1 fails (missing C010 qualifier), Attempt 2 fixes it
    calls = []

    def flaky_llm(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps(
                {
                    "editorial_guide": "導引",
                    "boundary_note": "",
                    "unit_cards": [
                        {
                            "unit_key": ukey,
                            "conclusions": [{"text": "永不得赦免是因為永遠不悔改。", "citations": ["C001"]}],
                            "evidence": [],
                            "qualifiers": [],
                            "opposed_positions": [],
                        }
                    ],
                },
                ensure_ascii=False,
            )
        assert "C010" in prompt  # violation feedback passed to retry
        return json.dumps(
            {
                "editorial_guide": "導引",
                "boundary_note": "",
                "unit_cards": [
                    {
                        "unit_key": ukey,
                        "conclusions": [{"text": "永不得赦免是因為永遠不悔改。", "citations": ["C001"]}],
                        "evidence": [],
                        "qualifiers": [{"text": "只要現在肯悔改神仍赦免。", "citations": ["C010"]}],
                        "opposed_positions": [],
                    }
                ],
            },
            ensure_ascii=False,
        )

    res = synthesize_grounded_answer(bundle, llm_fn=flaky_llm)
    assert res["d3_passed"] is True
    assert res["d3_attempts"] == 2
    assert res["d3_fallback"] is False

    # Always-bad LLM -> triggers Extractive Fallback cleanly
    def always_bad(_prompt: str) -> str:
        return json.dumps({"editorial_guide": "x", "unit_cards": []})

    fb_res = synthesize_grounded_answer(bundle, llm_fn=always_bad)
    assert fb_res["d3_passed"] is False
    assert fb_res["d3_attempts"] == 2
    assert fb_res["d3_fallback"] is True
    assert "Extractive Fallback" in fb_res["markdown"]
    assert verify_d3_answer(bundle, fb_res["structured_answer"]) == []


def test_unanswered_abstention_skips_llm():
    bundle = _sample_bundle("unanswered")
    bundle["units"] = []

    def should_not_call(_prompt: str) -> str:
        raise AssertionError("LLM must not be called for unanswered bundle")

    res = synthesize_grounded_answer(bundle, llm_fn=should_not_call)
    assert res["d3_passed"] is True
    assert res["d3_attempts"] == 0
    assert res["d3_fallback"] is False
    assert "尚未回答" in res["markdown"]
