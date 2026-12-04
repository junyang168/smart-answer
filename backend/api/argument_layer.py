"""Serve the argument layer of one source at a time, straight from the store.

`backend.pipeline.argument_layer_view` builds the same data for a standalone
file.  This router exists so the reviewer does not have to regenerate anything:
the store is the authority, and what the page shows is what it holds right now.

Nothing here writes.  A decision recorded against a claim goes through
`record_review` in the canonical repository, not through this view.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.api.canonical_repository.postgres_store import (
    PostgresKnowledgeStore,
    PostgresKnowledgeStoreError,
    database_url_from_env,
)
from backend.pipeline import argument_review
from backend.pipeline.argument_layer_qa import (
    DEFAULT_SYNTHESIS_MODEL,
    build_extractive_fallback,
    render_answer_markdown,
    synthesize_grounded_answer,
)
from backend.pipeline.argument_layer_search import ArgumentLayerSearchEngine
from backend.pipeline.argument_layer_view import ArgumentLayerReader

router = APIRouter(prefix="/admin/argument-layer", tags=["argument-layer-admin"])

# Building the whole corpus reads every node, edge and fragment, so the result
# is held until the store changes.  The fingerprint is one cheap query, which
# keeps a stale page impossible rather than merely unlikely.
_CACHE: dict[str, Any] = {"fingerprint": None, "data": None}


def _store() -> PostgresKnowledgeStore:
    try:
        return PostgresKnowledgeStore(database_url_from_env())
    except PostgresKnowledgeStoreError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _fingerprint(store: PostgresKnowledgeStore) -> tuple:
    with store.connect() as conn:
        row = conn.execute(
            """SELECT count(*), max(updated_at) FROM wang_knowledge.objects
                UNION ALL
               SELECT count(*), max(updated_at) FROM wang_knowledge.edges"""
        ).fetchall()
    return tuple((int(count), str(updated)) for count, updated in row)


def _data() -> dict[str, Any]:
    store = _store()
    try:
        fingerprint = _fingerprint(store)
        if _CACHE["fingerprint"] != fingerprint:
            _CACHE["data"] = ArgumentLayerReader(store).build()
            _CACHE["fingerprint"] = fingerprint
    except PostgresKnowledgeStoreError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return _CACHE["data"]


def _summary(source: dict[str, Any]) -> dict[str, Any]:
    return {
        key: source[key]
        for key in ("key", "title", "note", "source_type", "source_ids", "stats")
    }


@router.get("/sources")
def list_sources() -> dict[str, Any]:
    """Every source with its counts — enough for the overview, without the text."""
    data = _data()
    return {
        "lanes": data["lanes"],
        "totals": data["totals"],
        "sources": [_summary(source) for source in data["sources"]],
    }


@router.get("/search")
def search(q: str, limit: int = 40) -> dict[str, Any]:
    """Find a node anywhere in the corpus.

    A reviewer looking for what the professor said about 「人子」 has no way to
    know which of twenty-four sources to open first, so the search has to cross
    sources; scanning server-side keeps the page from having to hold all of it.
    """
    needle = q.strip()
    if not needle:
        return {"query": q, "total": 0, "hits": []}
    folded = needle.casefold()
    data = _data()
    kinds = (
        ("claim", "claims"),
        ("step", "steps"),
        ("question", "questions"),
        ("observation", "observations"),
        ("position", "positions"),
    )

    # An id typed in full is a request for one node, so it outranks the dozens
    # of statements that merely contain the same characters.  `E017` is a label
    # every source reuses, so a bare label stays a match rather than a jump.
    EXACT, PARTIAL_ID, TEXT = 0, 1, 2

    def rank(item: dict[str, Any], statement: str) -> int | None:
        item_id = str(item["id"]).casefold()
        label = str(item.get("label", "")).casefold()
        if folded in {item_id, label}:
            return EXACT
        if folded in item_id or folded in label:
            return PARTIAL_ID
        if folded in statement.casefold():
            return TEXT
        return None

    ranked: list[tuple[int, dict[str, Any]]] = []
    for source in data["sources"]:
        for kind, collection in kinds:
            for item in source[collection]:
                statement = item.get("statement", "")
                score = rank(item, statement)
                if score is None:
                    continue
                ranked.append(
                    (
                        score,
                        {
                            "kind": kind,
                            "id": item["id"],
                            "label": item["label"],
                            "statement": statement,
                            "source_key": source["key"],
                            "source_title": source["title"],
                        },
                    )
                )
    # A stable sort keeps claims ahead of the steps that produced them.
    ranked.sort(key=lambda entry: entry[0])
    hits = [entry[1] for entry in ranked]
    return {"query": q, "total": len(hits), "hits": hits[: max(1, min(limit, 200))]}


@router.get("/sources/{source_key}")
def source_detail(source_key: str) -> dict[str, Any]:
    data = _data()
    for source in data["sources"]:
        if source["key"] == source_key:
            return {"lanes": data["lanes"], "source": source}
    raise HTTPException(status_code=404, detail=f"沒有這個來源：{source_key}")


_QA_ENGINE_CACHE: dict[str, ArgumentLayerSearchEngine] = {}
_EVAL_KEY_PATH = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "wkp862_eval_key_v1.json"


class ArgumentLayerQARequest(BaseModel):
    question: str
    access_scope: Literal["internal", "public"] = "internal"
    mode: Literal["gpt-6.2-sol", "gemini-2.5-flash", "extractive"] = "gpt-6.2-sol"


def _qa_engine(access_scope: str) -> ArgumentLayerSearchEngine:
    if access_scope not in _QA_ENGINE_CACHE:
        with argument_review.connect() as conn:
            _QA_ENGINE_CACHE[access_scope] = ArgumentLayerSearchEngine.from_connection(
                conn, access_scope=access_scope
            )
    return _QA_ENGINE_CACHE[access_scope]


@router.get("/qa/presets")
def qa_presets() -> dict[str, Any]:
    """Return preset test questions from the 20-case Eval Key plus bare-scripture examples."""
    presets: list[dict[str, str]] = [
        {"id": "S01", "dimension": "bare_scripture", "question": "太 11:12", "expected_status": "answered"},
        {"id": "S02", "dimension": "bare_scripture", "question": "馬太福音 5:3-10", "expected_status": "answered"},
        {"id": "S03", "dimension": "bare_scripture", "question": "可 7:19", "expected_status": "partial"},
        {"id": "S04", "dimension": "bare_scripture", "question": "太 25", "expected_status": "insufficient_evidence"},
    ]
    if _EVAL_KEY_PATH.exists():
        data = json.loads(_EVAL_KEY_PATH.read_text(encoding="utf-8"))
        for c in data.get("cases") or []:
            presets.append(
                {
                    "id": str(c["id"]),
                    "dimension": str(c["dimension"]),
                    "question": str(c["question"]),
                    "expected_status": str(c["expected_status"]),
                }
            )
    return {"presets": presets}


@router.post("/qa")
def run_argument_qa(req: ArgumentLayerQARequest) -> dict[str, Any]:
    """Run Argument-Layer hybrid search, directed closure, and D3-verified synthesis."""
    q = req.question.strip()
    if not q:
        raise HTTPException(status_code=400, detail="問題不能為空")

    engine = _qa_engine(req.access_scope)
    bundle = engine.build_evidence_bundle(q)

    if req.mode == "extractive":
        structured = build_extractive_fallback(bundle)
        return {
            "question": q,
            "model": "extractive",
            "bundle": bundle,
            "answer_status": bundle["answer_status"],
            "status_reason": bundle["status_reason"],
            "d3_passed": True,
            "d3_attempts": 0,
            "d3_fallback": False,
            "d3_violations": [],
            "structured_answer": structured,
            "markdown": render_answer_markdown(bundle, structured, d3_fallback=False),
        }

    model = req.mode or DEFAULT_SYNTHESIS_MODEL
    res = synthesize_grounded_answer(bundle, model=model)
    return {
        "question": q,
        "model": model,
        "bundle": bundle,
        **res,
    }
