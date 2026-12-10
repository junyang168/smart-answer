"""Load a series argument (``series_argument_candidate_v3``, #889) into ``ARGUMENT_DATABASE_URL``.

The series ChangeSet (namespace ``SA-<series>``) owns only what the series layer adds:
the series question and the relations that run from unit Claims to series nodes.
A series node that reuses a unit Claim is that Claim's stored object; it is referenced,
never copied. Before writing, the loader checks:

1. Every unit is held by an applied unit ChangeSet whose ``unit-argument.json`` SHA-256
   equals the one the series argument was generated from.
2. ``series-verify.json`` was made for this exact ``series-argument.json``.
3. Every endpoint Claim and cited SourceFragment exists in the store.
4. The package validates with those Claims as external references.

Writes happen in one transaction, followed by a read-back of the ChangeSet and versions.
Status is always ``candidate``: only the owner can approve.

A theme argument (#913) loads the same way from ``themes/<theme>/`` under its own namespace
``ST-<series>-<theme>`` and key, so it never replaces the whole-series argument.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from psycopg.types.json import Jsonb

from backend.api.canonical_repository.postgres_store import normalize_package, record_content_sha
from backend.pipeline import argument_review
from backend.pipeline.knowledge_package_merge import validate_merged_package
from backend.pipeline.unit_argument_load import DEFAULT_DATA_BASE_DIR, _retire_unit, unit_holder

VERSION = "series_argument_candidate_v3"
SOURCE_KIND = "series_argument_v1"
REVIEW_STATUS = "candidate"
# Collections the series ChangeSet copies into its package only so validation can see them.
CONTEXT_COLLECTIONS = ("source_documents", "source_fragments")


def namespace(series_id: str, theme: Optional[str] = None) -> str:
    return f"ST-{series_id}-{theme}" if theme else f"SA-{series_id}"


def series_key(series_id: str, theme: Optional[str] = None) -> str:
    return f"series/{series_id}/theme/{theme}" if theme else f"series/{series_id}"


def unit_claim_id(series_id: str, ref: str) -> str:
    """``U05/C002`` -> the unit loader's stored Claim id."""
    unit, local = ref.split("/")
    return f"UA-{series_id}-{unit}-{local}"


def _fragment_key(series_id: str, sentence: dict[str, Any]) -> tuple[str, str, str]:
    return (f"UA-{series_id}-{sentence['unit']}-FR-", str(sentence["source_id"]), str(sentence["paragraph"]))


class Store:
    """The reads the loader needs; a class so tests can supply rows without a database."""

    def __init__(self, conn: Any):
        self.conn = conn

    def unit_change_set(self, series_id: str, unit_id: str) -> Optional[str]:
        return unit_holder(self.conn, series_id, unit_id)

    def objects(self, collection: str, ids: list[str]) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT object_id, payload FROM wang_knowledge.objects WHERE collection=%s AND object_id = ANY(%s)",
            (collection, ids),
        ).fetchall()
        return {str(r[0]): dict(r[1]) for r in rows}

    def fragment(self, prefix: str, source_id: str, paragraph: str) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            """
            SELECT payload FROM wang_knowledge.objects
             WHERE collection='source_fragments' AND object_id LIKE %s
               AND payload->>'source_id'=%s AND payload->>'paragraph_key'=%s
               AND review_status <> 'retired'
            """,
            (prefix + "%", source_id, paragraph),
        ).fetchone()
        return dict(row[0]) if row else None

    def series_holder(self, series_id: str, theme: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute(
            """
            SELECT change_set_id FROM wang_knowledge.change_sets c
             WHERE status='applied' AND metadata->>'series_argument_key'=%s
               AND NOT EXISTS (SELECT 1 FROM wang_knowledge.change_sets r
                                WHERE r.status='applied' AND r.metadata->>'replaces'=c.change_set_id)
             ORDER BY applied_at DESC LIMIT 1
            """,
            (series_key(series_id, theme),),
        ).fetchone()
        return str(row[0]) if row else None


def _strip(payload: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if k not in {"revision", "schema_version", "visibility"}}


def build_package(data: dict[str, Any], verify: dict[str, Any], store: Store, *, series_id: str,
                  theme: Optional[str] = None) -> dict[str, Any]:
    """The series package plus the context rows it cites; raises on anything missing."""
    if data.get("version") != VERSION:
        raise ValueError(f"unsupported series argument version: {data.get('version')!r}")
    ns = namespace(series_id, theme)
    sentences = data.get("sentences") or {}

    fragments: dict[str, dict[str, Any]] = {}

    def fragments_for(at: list[str]) -> list[str]:
        out: list[str] = []
        for x in at:
            row = sentences.get(x)
            if not row:
                raise ValueError(f"cited sentence {x} is not in series-argument.json")
            frag = store.fragment(*_fragment_key(series_id, row))
            if not frag:
                raise ValueError(f"no stored fragment for {x} ({row['source_id']} {row['paragraph']})")
            fid = frag["fragment_id"]
            fragments.setdefault(fid, _strip(frag))
            if fid not in out:
                out.append(fid)
        return out

    node_ref: dict[str, str] = {}
    new_claims: list[dict[str, Any]] = []
    new_claim_ids: set[str] = set()
    for sid, node in data["series_claims"].items():
        ref = node.get("existing_claim") or ""
        if ref:
            node_ref[sid] = unit_claim_id(series_id, ref)
        else:
            # Design §5: house a new cross-unit Claim under the theme/series namespace,
            # anchored to the lecture's stored SourceFragments from its summary sentences.
            new_cid = f"{ns}-{sid}"
            node_ref[sid] = new_cid
            new_claim_ids.add(new_cid)
            c_at = list(node.get("at") or [])
            c_frags = fragments_for(c_at)
            new_claims.append({
                "claim_id": new_cid,
                "series_node_id": sid,
                "statement": str(node.get("statement") or ""),
                "claim_type": "series_claim",
                "attribution": "professor",
                "scripture_refs": [],
                "topic_ids": [],
                "topic_terms": [],
                "evidence_step_ids": [],
                "opposed_position_ids": [],
                "source_fragment_id": c_frags[0],
                "source_fragment_ids": c_frags,
                "at": c_at,
                "review_status": REVIEW_STATUS,
                "maturity": REVIEW_STATUS,
            })
    if data["question"].get("existing_claim"):
        raise ValueError("a series question that reuses a unit Claim is not supported yet")
    question_id = f"{ns}-Q"
    node_ref["Q"] = question_id

    def endpoint(x: str) -> str:
        return node_ref.get(x) or unit_claim_id(series_id, x)

    claim_ids = sorted(
        {endpoint(e[k]) for e in data["edges"] for k in ("from_id", "to_id")}
        - {question_id}
        - new_claim_ids
    )
    stored = store.objects("claims", claim_ids) if claim_ids else {}
    missing = [c for c in claim_ids if c not in stored]
    if missing:
        raise ValueError(f"unit Claims not in the store: {missing}")

    verdict_by_edge = {(r["from"], r["to"]): r for r in verify.get("all") or []}
    q = data["question"]
    q_frags = fragments_for(q["at"])
    answer_ids: list[str] = []
    knowledge_relations: list[dict[str, Any]] = []
    claim_relations: list[dict[str, Any]] = []
    for i, e in enumerate(data["edges"], start=1):
        check = verdict_by_edge.get((e["from_id"], e["to_id"]))
        if not check:
            raise ValueError(f"edge {e['from_id']}->{e['to_id']} has no verification row")
        from_id, to_id = endpoint(e["from_id"]), endpoint(e["to_id"])
        row = dict(from_id=from_id, to_id=to_id, series_from_id=e["from_id"], series_to_id=e["to_id"],
                   relation_type=e["relation"], reason=e["reason"], at=list(e["at"]),
                   source_fragment_ids=fragments_for(e["at"]), attribution=e["attribution"],
                   series_check={"verdict": check["final"]["verdict"], "detail": check["final"]["detail"],
                                 "judge": check["judge"]},
                   review_status=REVIEW_STATUS)
        if to_id == question_id:
            if e["relation"] == "answers":
                answer_ids.append(from_id)
            knowledge_relations.append({"relation_id": f"{ns}-KR{i:04d}", **row})
        else:
            claim_relations.append({"claim_relation_id": f"{ns}-CR{i:04d}", **row})

    source_ids = sorted({f["source_id"] for f in fragments.values()})
    docs = store.objects("source_documents", source_ids)
    if len(docs) != len(source_ids):
        raise ValueError(f"source documents not in the store: {sorted(set(source_ids) - set(docs))}")
    # Context fragments are never written (owned() excludes CONTEXT_COLLECTIONS); align their
    # in-memory source_generation to the current stored SourceDocument when a shared lecture
    # was later re-synced by another unit.
    context_fragments = []
    for frag in fragments.values():
        doc = docs[frag["source_id"]]
        expected_sha = str(doc.get("source_body_sha256") or doc.get("source_sha256") or "")
        if expected_sha and str(frag.get("source_sha256") or "") != expected_sha:
            context_fragments.append({**frag, "source_sha256": expected_sha})
        else:
            context_fragments.append(frag)

    package = {
        "schema_version": "wang_shared_knowledge_v1.2",
        "package_id": f"THEME-{series_id}-{theme}" if theme else f"SERIES-{series_id}",
        "source_documents": [_strip(d) for d in docs.values()],
        "source_fragments": context_fragments,
        "questions": [{
            "question_id": question_id, "series_node_id": "Q", "text": q["statement"],
            "parts": q.get("parts") or [], "questioner": "professor", "question_type": "open_question",
            "answer_state": "answered" if answer_ids else "unanswered", "answer_claim_ids": answer_ids,
            "source_fragment_id": q_frags[0], "source_fragment_ids": q_frags, "at": list(q["at"]),
            "review_status": REVIEW_STATUS,
        }],
        "position_nodes": [], "observations": [], "evidence_steps": [], "claims": new_claims,
        "knowledge_relations": knowledge_relations,
        "claim_relations": claim_relations,
    }
    validate_merged_package(package, native_relations=True,
                            external_reference_records={"claims": [stored[c] for c in claim_ids]})
    return package


def owned(records: dict[str, dict[str, dict[str, Any]]], series_id: str,
          theme: Optional[str] = None) -> dict[str, dict[str, dict[str, Any]]]:
    """Only the series namespace's own rows are written; context rows belong to the units."""
    ns = namespace(series_id, theme) + "-"
    return {col: {oid: p for oid, p in vals.items() if oid.startswith(ns)}
            for col, vals in records.items() if col not in CONTEXT_COLLECTIONS}


def gates(folder: Path, data: dict[str, Any], store: Store, *, series_id: str) -> dict[str, Any]:
    arg_path = folder / "series-argument.json"
    arg_sha = hashlib.sha256(arg_path.read_bytes()).hexdigest()
    verify_path = folder / "series-verify.json"
    if not verify_path.exists():
        raise ValueError("missing series-verify.json")
    verify = json.loads(verify_path.read_text(encoding="utf-8"))
    if (verify.get("series_argument_sha256_after") or verify.get("series_argument_sha256")) != arg_sha:
        raise ValueError("series-verify.json was made for a different series-argument.json")
    unit_sets: dict[str, str] = {}
    for uid, sha in sorted((data.get("unit_sha256") or {}).items()):
        cs = store.unit_change_set(series_id, uid)
        if not cs:
            raise ValueError(f"unit {uid} is not loaded")
        if not cs.endswith("-" + sha[:12]):
            raise ValueError(f"unit {uid} is loaded as {cs}, not the version the series argument used ({sha[:12]})")
        unit_sets[uid] = cs
    return {"series_argument_sha256": arg_sha, "series_verify_sha256": hashlib.sha256(verify_path.read_bytes()).hexdigest(),
            "verify": verify, "unit_change_sets": unit_sets}


def _write(conn: Any, cs_id: str, col: str, oid: str, payload: dict[str, Any]) -> None:
    existing = conn.execute("SELECT revision FROM wang_knowledge.objects WHERE collection=%s AND object_id=%s",
                            (col, oid)).fetchone()
    max_ver = conn.execute("SELECT COALESCE(MAX(revision),0) FROM wang_knowledge.object_versions "
                           "WHERE collection=%s AND object_id=%s", (col, oid)).fetchone()
    rev = max(int(existing[0]) if existing else 0, int(max_ver[0])) + 1
    row = {**payload, "revision": rev}
    sha = record_content_sha(row)
    if existing:
        conn.execute("UPDATE wang_knowledge.objects SET revision=%s, review_status=%s, visibility=%s, "
                     "content_sha256=%s, payload=%s, updated_at=now() WHERE collection=%s AND object_id=%s",
                     (rev, row["review_status"], row["visibility"], sha, Jsonb(row), col, oid))
    else:
        conn.execute("INSERT INTO wang_knowledge.objects (collection, object_id, revision, review_status, visibility, "
                     "content_sha256, payload) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                     (col, oid, rev, row["review_status"], row["visibility"], sha, Jsonb(row)))
    conn.execute("INSERT INTO wang_knowledge.object_versions (collection, object_id, revision, content_sha256, payload, "
                 "change_set_id) VALUES (%s,%s,%s,%s,%s,%s)", (col, oid, rev, sha, Jsonb(row), cs_id))


def load_series(conn: Any, folder: Path, *, series_id: str, replaces: Optional[str] = None,
                dry_run: bool = False, store: Optional[Store] = None, theme: Optional[str] = None) -> dict[str, Any]:
    folder = Path(folder)
    store = store or Store(conn)
    data = json.loads((folder / "series-argument.json").read_text(encoding="utf-8"))
    g = gates(folder, data, store, series_id=series_id)
    if theme and (data.get("theme") or {}).get("id") != theme:
        raise ValueError(f"{folder} does not hold the argument of theme {theme}")
    package = build_package(data, g["verify"], store, series_id=series_id, theme=theme)
    records = owned(normalize_package(package), series_id, theme)
    counts = {col: len(v) for col, v in records.items() if v}
    kind = f"theme-argument-{series_id}-{theme}" if theme else f"series-argument-{series_id}"
    cs_id = f"{kind}-{g['series_argument_sha256'][:12]}"
    if dry_run:
        return {"dry_run": True, "change_set_id": cs_id, "counts": counts, "unit_change_sets": g["unit_change_sets"]}

    current = store.series_holder(series_id, theme)
    key = series_key(series_id, theme)
    if current != replaces:
        raise ValueError(f"{key} is held by {current!r}; pass --replaces {current}"
                         if current else f"{key} is not held by {replaces!r}")
    meta = {
        "series_argument_key": key, "series_id": series_id, "theme": data.get("theme"),
        "series_argument_sha256": g["series_argument_sha256"], "series_verify_sha256": g["series_verify_sha256"],
        "unit_sha256": data.get("unit_sha256"), "unit_change_sets": g["unit_change_sets"],
        "series_claims": data["series_claims"], "unit_claim_places": data.get("unit_claim_places") or [],
        "demoted_refutations": data.get("demoted_refutations") or [], "model": data.get("model"),
        "relabeled": g["verify"].get("relabeled") or [],
    }
    if replaces:
        meta["replaces"] = replaces
    with conn.transaction():
        conn.execute("INSERT INTO wang_knowledge.change_sets (change_set_id, fingerprint_sha256, package_id, source_kind, "
                     "source_sha256, status, metadata, applied_at) VALUES (%s,%s,%s,%s,%s,'applied',%s,now())",
                     (cs_id, g["series_argument_sha256"], package["package_id"], SOURCE_KIND,
                      g["series_argument_sha256"], Jsonb(meta)))
        for col, vals in records.items():
            for oid, payload in vals.items():
                _write(conn, cs_id, col, oid, payload)
        retired = _retire_unit(conn, replaces, records, cs_id) if replaces else {}

    stored = conn.execute("SELECT status FROM wang_knowledge.change_sets WHERE change_set_id=%s", (cs_id,)).fetchone()
    versions = conn.execute("SELECT collection, object_id, payload FROM wang_knowledge.object_versions "
                            "WHERE change_set_id=%s", (cs_id,)).fetchall()
    back = {(str(c), str(o)): dict(p) for c, o, p in versions}
    for col, vals in records.items():
        for oid, payload in vals.items():
            got = back.get((col, oid))
            if not got or any(got.get(k) != v for k, v in payload.items()):
                raise RuntimeError(f"read-back differs for {col}/{oid}")
    if not stored or stored[0] != "applied":
        raise RuntimeError(f"read-back failed for change_set {cs_id}")
    return {"change_set_id": cs_id, "written": counts, "retired": retired, "stored_versions": len(back),
            "unit_change_sets": g["unit_change_sets"], "read_back": "matches"}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", required=True)
    parser.add_argument("--data-base-dir", type=Path, default=DEFAULT_DATA_BASE_DIR)
    parser.add_argument("--replaces", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--theme", default=None, help="Load themes/<theme>/ as a theme argument (#913)")
    args = parser.parse_args(argv)
    folder = args.data_base_dir / "unit_argument_series" / args.series
    if args.theme:
        folder = folder / "themes" / args.theme
    with argument_review.connect() as conn:
        res = load_series(conn, folder, series_id=args.series, replaces=args.replaces, dry_run=args.dry_run,
                          theme=args.theme)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
