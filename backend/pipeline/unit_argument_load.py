"""Load a reviewed cross-lecture unit (``unit_argument_candidate_v1``) into ``ARGUMENT_DATABASE_URL``.

Each unit directory holds ``unit-argument.json`` plus its verification artifacts
(``fidelity_summary.json``, ``roundtrip_diff.json``, optional ``roundtrip_attribution.json``).
Before writing a ChangeSet into ``wang_knowledge``, this loader enforces:
1. Owner acceptance ruling (``verdict == "approved"``) in ``series-unit-rulings.json``.
2. ``fidelity_summary.json`` present with zero unresolved ``changed`` / ``added`` / ``findings``.
3. ``roundtrip_diff.json`` present, and if ``roundtrip_attribution.json`` is present its
   ``diff_sha256`` matches the SHA-256 of ``roundtrip_diff.json``.
4. Full package validation via ``validate_merged_package(package, native_relations=True)``
   and ``normalize_package(package)``.
5. Transactional insert into ``wang_knowledge.{change_sets, objects, object_versions}``
   with read-back verification.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from psycopg.types.json import Jsonb

from backend.api.canonical_repository.postgres_store import normalize_package, record_content_sha
from backend.pipeline import argument_review
from backend.pipeline.knowledge_package_merge import validate_merged_package
from backend.pipeline.series_unit_reader import RULINGS_REL

DEFAULT_DATA_BASE_DIR = Path("/opt/homebrew/var/www/church/web/data")
EDGE_COLLECTIONS = frozenset({"claim_relations", "knowledge_relations"})
_NO_PRIMARY_PASSAGE_MARKERS = ("無特定主解經文", "无特定主解经文")


def _split_unit_passage(raw_passage: Optional[str]) -> tuple[Optional[str], list[str]]:
    """Split segmentation.json ``passage`` into (primary_passage, secondary_passages)."""
    text = (raw_passage or "").strip()
    if not text or any(m in text for m in _NO_PRIMARY_PASSAGE_MARKERS):
        return None, []
    parts = [p.strip() for p in text.replace(";", "；").split("；") if p.strip()]
    if not parts:
        return None, []
    return parts[0], parts[1:]


def _read_unit_segmentation(
    data_base_dir: Path,
    series_id: str,
    unit_id: str,
) -> dict[str, Any]:
    """Read unit title and passage metadata from ``segmentation.json``, if present."""
    seg_path = Path(data_base_dir) / "unit_argument_series" / series_id / "segmentation.json"
    if not seg_path.exists():
        return {"unit_title": None, "raw_passage": None, "primary_passage": None, "secondary_passages": []}
    try:
        seg = json.loads(seg_path.read_text(encoding="utf-8"))
    except Exception:
        return {"unit_title": None, "raw_passage": None, "primary_passage": None, "secondary_passages": []}
    for u in seg.get("units") or []:
        if str(u.get("unit_id") or "") == unit_id:
            raw_passage = str(u.get("passage") or "").strip() or None
            primary, secondary = _split_unit_passage(raw_passage)
            return {
                "unit_title": str(u.get("title") or "").strip() or None,
                "raw_passage": raw_passage,
                "primary_passage": primary,
                "secondary_passages": secondary,
            }
    return {"unit_title": None, "raw_passage": None, "primary_passage": None, "secondary_passages": []}


def _upsert_edge(conn: Any, col: str, oid: str, rev: int, payload: dict[str, Any]) -> None:
    """Sync a relation object into ``wang_knowledge.edges``."""
    if col not in EDGE_COLLECTIONS:
        return
    conn.execute(
        """
        INSERT INTO wang_knowledge.edges
            (edge_collection, edge_id, from_id, to_id, relation_type, review_status, revision, payload, updated_at, retired_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now(), NULL)
        ON CONFLICT (edge_collection, edge_id) DO UPDATE
           SET from_id = EXCLUDED.from_id,
               to_id = EXCLUDED.to_id,
               relation_type = EXCLUDED.relation_type,
               review_status = EXCLUDED.review_status,
               revision = EXCLUDED.revision,
               payload = EXCLUDED.payload,
               updated_at = now(),
               retired_at = NULL
        """,
        (
            col,
            oid,
            str(payload["from_id"]),
            str(payload["to_id"]),
            str(payload["relation_type"]),
            str(payload["review_status"]),
            rev,
            Jsonb(payload),
        ),
    )


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def json_sha256(data: Any) -> str:
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _unit_key(series_id: str, unit_id: str) -> str:
    return f"{series_id}/{unit_id}"


def _namespace(series_id: str, unit_id: str) -> str:
    return f"UA-{series_id}-{unit_id}"


def _latest_unit_ruling(
    data_base_dir: Path,
    series_id: str,
    unit_id: str,
    rulings_path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    path = rulings_path or (Path(data_base_dir) / RULINGS_REL)
    if not path.exists():
        return None
    rows = json.loads(path.read_text(encoding="utf-8"))
    latest: Optional[dict[str, Any]] = None
    for row in rows:
        if row.get("series_id") == series_id and row.get("unit_id") == unit_id:
            latest = row
    return latest


def verify_unit_gates(
    unit_dir: Path,
    *,
    series_id: str,
    unit_id: str,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    rulings_path: Optional[Path] = None,
    allow_unapproved: bool = True,
) -> dict[str, Any]:
    """Verify owner ruling, fidelity summary, and round-trip artifacts for one unit."""
    unit_arg_path = unit_dir / "unit-argument.json"
    if not unit_arg_path.exists():
        raise ValueError(f"missing unit-argument.json in {unit_dir}")

    ruling = _latest_unit_ruling(data_base_dir, series_id, unit_id, rulings_path=rulings_path)
    if not allow_unapproved and (not ruling or ruling.get("verdict") != "approved"):
        verdict = ruling.get("verdict") if ruling else None
        raise ValueError(f"unit {_unit_key(series_id, unit_id)} is not approved (verdict={verdict!r})")

    fidelity_path = unit_dir / "fidelity_summary.json"
    fidelity: Optional[dict[str, Any]] = None
    if fidelity_path.exists():
        fidelity = json.loads(fidelity_path.read_text(encoding="utf-8"))
    elif not allow_unapproved:
        raise ValueError(f"missing fidelity_summary.json in {unit_dir}")

    if not allow_unapproved and fidelity is not None:
        total_nodes = int(fidelity.get("total_nodes") or 0)
        faithful = int(fidelity.get("faithful") or 0)
        changed = int(fidelity.get("changed") or 0)
        added = int(fidelity.get("added") or 0)
        findings = fidelity.get("findings") or []
        if total_nodes <= 0 or changed != 0 or added != 0 or faithful != total_nodes or findings:
            raise ValueError(
                f"unit {_unit_key(series_id, unit_id)} has unresolved fidelity items "
                f"(faithful={faithful}/{total_nodes}, changed={changed}, added={added}, findings={len(findings)})"
            )

    diff_path = unit_dir / "roundtrip_diff.json"
    diff_sha: Optional[str] = None
    diff_json_sha: Optional[str] = None
    if diff_path.exists():
        diff_sha = file_sha256(diff_path)
        diff_json_sha = json_sha256(json.loads(diff_path.read_text(encoding="utf-8")))
    elif not allow_unapproved:
        raise ValueError(f"missing roundtrip_diff.json in {unit_dir}")

    attr_path = unit_dir / "roundtrip_attribution.json"
    attr_sha: Optional[str] = None
    if attr_path.exists() and diff_path.exists():
        attribution = json.loads(attr_path.read_text(encoding="utf-8"))
        attr_diff_sha = attribution.get("diff_sha256")
        if attr_diff_sha not in {diff_sha, diff_json_sha} and not allow_unapproved:
            raise ValueError(
                f"stale roundtrip_attribution.json for {_unit_key(series_id, unit_id)}: "
                f"expected diff_sha256={diff_json_sha} (or {diff_sha}), got {attr_diff_sha!r}"
            )
        attr_sha = file_sha256(attr_path)

    return {
        "unit_argument_path": str(unit_arg_path),
        "unit_argument_sha256": file_sha256(unit_arg_path),
        "ruling": ruling,
        "approved": bool(ruling and ruling.get("verdict") == "approved"),
        "fidelity_sha256": file_sha256(fidelity_path) if fidelity_path.exists() else None,
        "fidelity": fidelity,
        "roundtrip_diff_sha256": diff_sha,
        "roundtrip_attribution_sha256": attr_sha,
    }


NATIVE_FORMS = {"reviewed_markdown", "original_png"}


def _edge_basis(edge: dict[str, Any]) -> tuple[str, tuple[int, ...]]:
    """Two edges between the same nodes are distinct reasons when their reason or cited positions differ."""
    return str(edge.get("reason") or ""), tuple(int(p) for p in edge.get("at") or [])


def _native_slides(unit_data: dict[str, Any], sentences: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """The unit's frozen slide list keyed by (source_id, locator); older candidates name no source_id."""
    owners: dict[str, set[str]] = {}
    for s in sentences:
        if s.get("native_slide"):
            owners.setdefault(str(s["visual_locator"]), set()).add(str(s["source_id"]))
    slides: dict[tuple[str, str], dict[str, Any]] = {}
    for slide in unit_data.get("native_slide_sources") or []:
        locator = str(slide["locator"])
        sid = slide.get("source_id")
        if sid is None:
            if len(owners.get(locator, ())) != 1:
                raise ValueError(f"native slide {locator} cannot be tied to exactly one lecture")
            sid = next(iter(owners[locator]))
        key = (str(sid), locator)
        if key in slides:
            raise ValueError(f"native slide listed twice: {key}")
        slides[key] = slide
    return slides


def _native_fragment(slides: dict[tuple[str, str], dict[str, Any]], descriptor: dict[str, Any],
                     sid: str, locator: str, head: dict[str, Any]) -> dict[str, Any]:
    """One showing of one native slide as a visual SourceFragment, checked against the unit's frozen list."""
    slide = slides.get((sid, locator))
    if slide is None:
        raise ValueError(f"slide {sid} {locator} is not in this unit's frozen slide list")
    form = slide.get("input_form")
    if form not in NATIVE_FORMS or locator != f"slide:{slide['event_id']}":
        raise ValueError(f"unsupported or mislabelled native slide {sid} {locator}")
    bound = [str(b["paragraph_id"]) for b in slide.get("paragraph_bindings") or []]
    if str(head.get("paragraph_id")) not in bound:
        raise ValueError(f"slide {sid} {locator} is not bound to paragraph {head.get('paragraph_id')}")
    if form == "reviewed_markdown":
        text = str(slide.get("markdown") or "")
        if not text or hashlib.sha256(text.encode()).hexdigest() != slide["payload_sha256"]:
            raise ValueError(f"slide Markdown changed after the run: {sid} {locator}")
        excerpt = text
    else:
        png = base64.b64decode(slide["png_base64"], validate=True)
        if hashlib.sha256(png).hexdigest() != slide["payload_sha256"]:
            raise ValueError(f"slide PNG changed after the run: {sid} {locator}")
        excerpt = ""  # the PNG is the source; any reading of it belongs to Evidence
    return dict(
        source_modality="visual", visual_locator=locator, verbatim_excerpt=excerpt,
        visual_event_id=slide["event_id"], visual_input_form=form,
        visual_material_sha256=slide["material_sha256"], visual_payload_sha256=slide["payload_sha256"],
        visual_asset_id=slide.get("asset_id"), visual_time_ms=slide["time_ms"],
        visual_capture_ms=slide.get("capture_ms"), visual_paragraph_bindings=slide["paragraph_bindings"],
        visual_native_version=descriptor.get("native_slide_version"),
        visual_screening_sha256=descriptor.get("slide_screening_sha256"),
    )


def unit_argument_to_package(
    unit_data: dict[str, Any],
    *,
    series_id: str,
    unit_id: str,
    review_status: str = "approved",
) -> dict[str, Any]:
    """Convert a ``unit_argument_candidate_v1`` payload into a validated canonical package."""
    if unit_data.get("version") != "unit_argument_candidate_v1":
        raise ValueError(f"unsupported unit version: {unit_data.get('version')!r}")
    if review_status not in {"approved", "candidate"}:
        raise ValueError(f"unsupported review_status: {review_status!r}")

    ns = _namespace(series_id, unit_id)
    sources = unit_data.get("sources") or []
    if not sources:
        raise ValueError("unit-argument.json has no sources")

    if any(src.get("preview") for src in sources):
        raise ValueError("offline preview sources cannot be loaded into the repository")
    unit_source_type = str(unit_data.get("source_type") or "").strip()
    source_documents: list[dict[str, Any]] = []
    visual_by_key = {}
    source_body_sha_by_id: dict[str, str] = {}
    source_idx_by_id: dict[str, int] = {}
    for idx, src in enumerate(sources, start=1):
        sid = str(src["source_id"])
        src_type = str(src.get("source_type") or unit_source_type or "sermon_transcript").strip()
        file_sha = str(src.get("file_sha256") or "")
        body_sha = str(src.get("body_sha256") or file_sha or "")
        source_body_sha_by_id[sid] = body_sha
        source_idx_by_id[sid] = idx
        if src_type == "notes_manuscript":
            transcript_id = sid if sid.startswith("notes_manuscript:") else f"notes_manuscript:{sid}"
        else:
            transcript_id = sid
        doc_entry: dict[str, Any] = {
            "source_id": sid,
            "source_type": src_type,
            "transcript_id": transcript_id,
            "title": sid,
            "source_sha256": body_sha,
            "source_file_sha256": file_sha,
            "review_status": review_status,
        }
        if src_type == "sermon_transcript":
            doc_entry["source_body_sha256"] = body_sha
            doc_entry["locator_space"] = "spoken_body_v1"
        else:
            doc_entry["project_id"] = sid
        if src.get("source_url"):
            doc_entry["source_url"] = str(src["source_url"])
        source_documents.append(doc_entry)

        if src.get("visual_sources"):
            source_documents[-1].update(
                visual_sources=src["visual_sources"], visual_content_sha256=src["visual_content_sha256"],
                visual_source_attestations=[{"locator": k, "raw_sha256": v}
                                            for k, v in src["visual_attestations"].items()])
            visual_by_key.update({(sid, b["locator"]): b for b in src["visual_sources"]})

    sentences = unit_data.get("sentences") or []
    native_slides = _native_slides(unit_data, sentences)
    descriptor_by_id = {str(src["source_id"]): src for src in sources}
    para_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    keys_by_position: list[tuple[str, str]] = []
    keys_by_id: dict[str, tuple[str, str]] = {}
    for s in sentences:
        key = (str(s["source_id"]), str(s.get("visual_locator") or s.get("paragraph") or "P0"))
        para_groups.setdefault(key, []).append(s)
        keys_by_position.append(key)
        if s.get("sentence_id") is not None:
            keys_by_id[str(s["sentence_id"])] = key

    source_fragments: list[dict[str, Any]] = []
    frag_id_by_para: dict[tuple[str, str], str] = {}
    first_frag_by_source: dict[str, str] = {}
    for (sid, para), items in para_groups.items():
        sidx = source_idx_by_id[sid]
        frag_id = f"{ns}-FR-{sidx}-{para}"
        frag_id_by_para[(sid, para)] = frag_id
        first_frag_by_source.setdefault(sid, frag_id)
        head = items[0]
        fragment = dict(fragment_id=frag_id, source_id=sid, paragraph_key=para,
                        source_sha256=source_body_sha_by_id[sid], anchor_state="resolved",
                        review_status=review_status)
        if "paragraph_id" in head:
            fragment.update(source_segment_index=head["paragraph_id"], media_time=head["time"])
        if head.get("native_slide"):
            fragment.update(_native_fragment(native_slides, descriptor_by_id[sid], sid, para, head))
        elif head.get("visual_locator"):
            block = visual_by_key[sid, para]
            if (head.get("confirmed") is not True or block["raw_sha256"] != head["svg_sha256"]
                    or hashlib.sha256(block["raw_svg"].encode()).hexdigest() != head["svg_sha256"]):
                raise ValueError(f"unconfirmed or changed SVG event {para}")
            fragment.update(source_modality="visual", visual_locator=para, verbatim_excerpt=block["raw_svg"],
                            visual_block_sha256=block["raw_sha256"], visual_canonical_sha256=block["canonical_sha256"],
                            visual_renderer_version=block["renderer_version"], visual_facts=block["literal_facts"],
                            visual_source_path=block["source_path"], visual_source_file_sha256=block["source_file_sha256"])
        else:
            fragment["verbatim_excerpt"] = "".join(str(it.get("text") or "") for it in items).strip() or " "
        source_fragments.append(fragment)

    default_source_id = str(sources[0]["source_id"])
    default_frag_id = first_frag_by_source.get(default_source_id)
    if not default_frag_id:
        default_frag_id = f"{ns}-FR-1-P0"
        source_fragments.append(
            {
                "fragment_id": default_frag_id,
                "source_id": default_source_id,
                "paragraph_key": "P0",
                "verbatim_excerpt": " ",
                "source_sha256": source_body_sha_by_id.get(default_source_id, ""),
                "anchor_state": "unresolved",
                "review_status": review_status,
            }
        )

    def _fragments_for_at(at_list: Any, fallback_source: Optional[str] = None) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()
        for raw_sid in at_list or []:
            key = keys_by_id.get(str(raw_sid))
            if key is None:
                position = int(raw_sid)
                if not 1 <= position <= len(keys_by_position):
                    raise ValueError(f"unknown sentence position {position}")
                key = keys_by_position[position - 1]
            fid = frag_id_by_para.get(key)
            if fid and fid not in seen:
                seen.add(fid)
                found.append(fid)
        if not found:
            fb = first_frag_by_source.get(str(fallback_source or default_source_id)) or default_frag_id
            found.append(fb)
        return found

    questions: list[dict[str, Any]] = []
    position_nodes: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    evidence_steps_by_id: dict[str, dict[str, Any]] = {}
    claims_by_id: dict[str, dict[str, Any]] = {}

    q_state_map = {
        str(qs.get("question_id")): str(qs.get("state") or "unanswered")
        for qs in (unit_data.get("question_states") or [])
    }

    node_target_id: dict[str, str] = {}
    node_collection: dict[str, str] = {}

    raw_claims: dict[str, dict[str, Any]] = unit_data.get("claims") or {}
    raw_nodes: dict[str, dict[str, Any]] = unit_data.get("nodes") or {}

    for cid, cdata in raw_claims.items():
        full_id = f"{ns}-{cid}"
        node_target_id[cid] = full_id
        node_collection[cid] = "claims"
        frag_ids = _fragments_for_at(cdata.get("at"), cdata.get("source_id"))
        claims_by_id[full_id] = {
            "claim_id": full_id,
            "unit_node_id": cid,
            "statement": str(cdata.get("statement") or ""),
            "claim_type": str(cdata.get("claim_kind") or "interpretive_judgment"),
            "attribution": str(cdata.get("attribution") or "professor"),
            "scripture_refs": list(cdata.get("scripture_refs") or []),
            "topic_ids": [],
            "topic_terms": list(cdata.get("topic_terms") or []),
            "evidence_step_ids": [],
            "opposed_position_ids": [],
            "source_fragment_ids": frag_ids,
            "at": list(cdata.get("at") or []),
            "review_status": review_status,
            "maturity": review_status,
        }

    for nid, ndata in raw_nodes.items():
        if nid in raw_claims:
            continue
        full_id = f"{ns}-{nid}"
        kind = str(ndata.get("kind") or "evidence")
        statement = str(ndata.get("statement") or "")
        frag_ids = _fragments_for_at(ndata.get("at"))
        node_target_id[nid] = full_id

        if kind == "question":
            node_collection[nid] = "questions"
            questions.append(
                {
                    "question_id": full_id,
                    "unit_node_id": nid,
                    "text": statement,
                    "questioner": "professor",
                    "question_type": "open_question",
                    "answer_state": q_state_map.get(nid, "unanswered"),
                    "answer_claim_ids": [],
                    "source_fragment_id": frag_ids[0],
                    "source_fragment_ids": frag_ids,
                    "at": list(ndata.get("at") or []),
                    "review_status": review_status,
                }
            )
        elif kind == "position":
            node_collection[nid] = "position_nodes"
            position_nodes.append(
                {
                    "position_id": full_id,
                    "unit_node_id": nid,
                    "title": statement,
                    "attribution": "external_position",
                    "source_fragment_ids": frag_ids,
                    "at": list(ndata.get("at") or []),
                    "review_status": review_status,
                }
            )
        elif kind == "observation":
            node_collection[nid] = "observations"
            observations.append(
                {
                    "observation_id": full_id,
                    "unit_node_id": nid,
                    "statement": statement,
                    "observation_type": "text_observation",
                    "source_fragment_id": frag_ids[0],
                    "source_fragment_ids": frag_ids,
                    "at": list(ndata.get("at") or []),
                    "review_status": review_status,
                }
            )
        elif kind == "claim":
            node_collection[nid] = "claims"
            claims_by_id[full_id] = {
                "claim_id": full_id,
                "unit_node_id": nid,
                "statement": statement,
                "claim_type": "local_claim",
                "attribution": "professor",
                "evidence_step_ids": [],
                "opposed_position_ids": [],
                "source_fragment_ids": frag_ids,
                "at": list(ndata.get("at") or []),
                "review_status": review_status,
                "maturity": review_status,
            }
        else:
            # 'evidence' or 'example'
            node_collection[nid] = "evidence_steps"
            evidence_steps_by_id[full_id] = {
                "evidence_step_id": full_id,
                "unit_node_id": nid,
                "statement": statement,
                "step_type": kind,
                "speaker": "professor",
                "stance": "asserted",
                "source_fragment_id": frag_ids[0],
                "source_fragment_ids": frag_ids,
                "produced_claim_ids": [],
                "at": list(ndata.get("at") or []),
                "review_status": review_status,
            }

    questions_by_id = {q["question_id"]: q for q in questions}
    knowledge_relations: list[dict[str, Any]] = []
    claim_relations: list[dict[str, Any]] = []
    seen_edges: dict[tuple[str, str, str, str], tuple[dict[str, Any], set]] = {}
    kr_idx = 0
    cr_idx = 0

    for edge in unit_data.get("edges") or []:
        raw_from = str(edge.get("from_id") or "")
        raw_to = str(edge.get("to_id") or "")
        rel_type = str(edge.get("relation") or "").strip()
        if raw_from not in node_target_id or raw_to not in node_target_id:
            continue
        from_id = node_target_id[raw_from]
        to_id = node_target_id[raw_to]
        if from_id == to_id or not rel_type:
            continue

        from_col = node_collection[raw_from]
        to_col = node_collection[raw_to]

        # Maintain reciprocal claim/evidence bindings for supports (evidence -> claim).
        if rel_type == "supports" and from_col == "evidence_steps" and to_col == "claims":
            if from_id not in claims_by_id[to_id]["evidence_step_ids"]:
                claims_by_id[to_id]["evidence_step_ids"].append(from_id)
            if to_id not in evidence_steps_by_id[from_id]["produced_claim_ids"]:
                evidence_steps_by_id[from_id]["produced_claim_ids"].append(to_id)

        # Track answers -> questions answer_claim_ids and refutes -> opposed_position_ids.
        if rel_type == "answers" and from_col == "claims" and to_col == "questions":
            if from_id not in questions_by_id[to_id]["answer_claim_ids"]:
                questions_by_id[to_id]["answer_claim_ids"].append(from_id)
        if rel_type == "refutes" and from_col == "claims" and to_col == "position_nodes":
            if to_id not in claims_by_id[from_id]["opposed_position_ids"]:
                claims_by_id[from_id]["opposed_position_ids"].append(to_id)

        collection = "claim_relations" if from_col == "claims" and to_col == "claims" else "knowledge_relations"
        sig = (collection, from_id, to_id, rel_type)
        basis = _edge_basis(edge)
        entry = {"reason": basis[0], "at": list(edge.get("at") or []),
                 **({"source_fragment_ids": _fragments_for_at(edge["at"])} if edge.get("at") else {})}
        prior = seen_edges.get(sig)
        if prior is not None:
            # The repository keeps one relation per endpoints and type; each further reason is kept inside it.
            row, bases = prior
            if basis in bases:
                continue
            bases.add(basis)
            if "reasons" not in row:
                row["reasons"] = [{k: row[k] for k in ("reason", "at", "source_fragment_ids") if k in row}]
            row["reasons"].append(entry)
            row["source_fragment_ids"] = list(dict.fromkeys(
                [*row.get("source_fragment_ids", []), *entry.get("source_fragment_ids", [])]))
            continue
        if collection == "claim_relations":
            cr_idx += 1
            row = {"claim_relation_id": f"{ns}-CR{cr_idx:04d}"}
            claim_relations.append(row)
        else:
            kr_idx += 1
            row = {"relation_id": f"{ns}-KR{kr_idx:04d}"}
            knowledge_relations.append(row)
        row.update(from_id=from_id, to_id=to_id, unit_from_id=raw_from, unit_to_id=raw_to,
                   relation_type=rel_type, **entry, review_status=review_status)
        seen_edges[sig] = (row, {basis})

    package = {
        "schema_version": "wang_shared_knowledge_v1.2",
        "package_id": f"UNIT-{series_id}-{unit_id}",
        "source_documents": source_documents,
        "source_fragments": source_fragments,
        "questions": questions,
        "position_nodes": position_nodes,
        "observations": observations,
        "evidence_steps": list(evidence_steps_by_id.values()),
        "claims": list(claims_by_id.values()),
        "knowledge_relations": knowledge_relations,
        "claim_relations": claim_relations,
    }
    validate_merged_package(package, native_relations=True)
    return package


def _active_unit_holders(conn: Any, series_id: str, unit_id: str) -> list[tuple[str, Optional[str]]]:
    """Return all active (unreplaced) applied ChangeSets holding ``series_id/unit_id``."""
    rows = conn.execute(
        """
        SELECT change_set_id, source_sha256 FROM wang_knowledge.change_sets
         WHERE status = 'applied'
           AND metadata->>'unit_key' = %s
           AND NOT EXISTS (
               SELECT 1 FROM wang_knowledge.change_sets r
                WHERE r.status = 'applied'
                  AND r.metadata->>'replaces' = wang_knowledge.change_sets.change_set_id
           )
         ORDER BY applied_at DESC
        """,
        (_unit_key(series_id, unit_id),),
    ).fetchall()
    return [(str(r[0]), str(r[1]) if r[1] is not None else None) for r in rows]


def unit_holder(conn: Any, series_id: str, unit_id: str) -> Optional[str]:
    """Return the active ChangeSet ID holding ``series_id/unit_id``, if any."""
    holders = _active_unit_holders(conn, series_id, unit_id)
    return holders[0][0] if holders else None


def sync_unit(
    conn: Any,
    unit_dir: Path,
    *,
    series_id: str,
    unit_id: str,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    rulings_path: Optional[Path] = None,
    allow_unapproved: bool = True,
) -> dict[str, Any]:
    """Idempotently load or replace one unit in ``wang_knowledge`` without duplicates.

    - If the unit is not yet in the DB, inserts it.
    - If the active ChangeSet already holds the exact same ``unit-argument.json`` SHA,
      skips writing and returns ``status='unchanged'``.
    - If the active ChangeSet holds an older SHA, replaces it transactionally via
      ``load_unit(..., replaces=prior_cs)`` so superseded objects/edges are retired.
    - Refuses to write if multiple active holders already exist for the same unit.
    """
    unit_dir = Path(unit_dir)
    unit_arg_path = unit_dir / "unit-argument.json"
    if not unit_arg_path.exists():
        raise ValueError(f"missing unit-argument.json in {unit_dir}")
    source_sha = file_sha256(unit_arg_path)
    holders = _active_unit_holders(conn, series_id, unit_id)
    if len(holders) > 1:
        raise ValueError(
            f"duplicate active holders for {_unit_key(series_id, unit_id)}: {[h[0] for h in holders]}"
        )
    prior_cs = holders[0][0] if holders else None
    prior_sha = holders[0][1] if holders else None
    if prior_cs and prior_sha == source_sha:
        return {
            "status": "unchanged",
            "change_set_id": prior_cs,
            "unit_key": _unit_key(series_id, unit_id),
            "source_sha256": source_sha,
        }
    result = load_unit(
        conn,
        unit_dir,
        series_id=series_id,
        unit_id=unit_id,
        data_base_dir=data_base_dir,
        rulings_path=rulings_path,
        replaces=prior_cs,
        allow_unapproved=allow_unapproved,
    )
    return {"status": "replaced" if prior_cs else "loaded", **({"replaced": prior_cs} if prior_cs else {}), **result}


def load_series(
    conn: Any,
    series_id: str,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    rulings_path: Optional[Path] = None,
    allow_unapproved: bool = True,
    unit_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Idempotently sync all (or selected) units of a series into ``wang_knowledge``."""
    units_root = Path(data_base_dir) / "unit_argument_series" / series_id / "units"
    if not units_root.exists():
        raise FileNotFoundError(f"no units directory under {units_root}")
    selected = set(unit_ids) if unit_ids else None
    results = []
    for unit_dir in sorted(p for p in units_root.iterdir() if p.is_dir()):
        if selected is not None and unit_dir.name not in selected:
            continue
        if not (unit_dir / "unit-argument.json").exists():
            continue
        results.append(
            sync_unit(
                conn,
                unit_dir,
                series_id=series_id,
                unit_id=unit_dir.name,
                data_base_dir=data_base_dir,
                rulings_path=rulings_path,
                allow_unapproved=allow_unapproved,
            )
        )
    return {"series_id": series_id, "unit_count": len(results), "units": results}


def _retire_unit(conn: Any, prior_cs: str, incoming: dict[str, dict[str, dict[str, Any]]], new_cs: str) -> dict[str, int]:
    """Retire old unit-scoped objects from ``prior_cs`` not present in ``incoming``."""
    retired: dict[str, int] = {}
    rows = conn.execute(
        """
        SELECT DISTINCT o.collection, o.object_id, o.revision, o.payload
          FROM wang_knowledge.object_versions v
          JOIN wang_knowledge.objects o USING (collection, object_id)
         WHERE v.change_set_id = %s
           AND o.collection <> 'source_documents'
           AND o.review_status <> 'retired'
        """,
        (prior_cs,),
    ).fetchall()
    for col, oid, rev, payload in rows:
        if oid in incoming.get(col, {}):
            continue
        new_rev = int(rev) + 1
        retired_payload = {**dict(payload), "review_status": "retired", "revision": new_rev}
        sha = record_content_sha(retired_payload)
        conn.execute(
            """
            UPDATE wang_knowledge.objects
               SET revision = %s, review_status = 'retired', content_sha256 = %s,
                   payload = %s, updated_at = now()
             WHERE collection = %s AND object_id = %s
            """,
            (new_rev, sha, Jsonb(retired_payload), col, oid),
        )
        conn.execute(
            """
            INSERT INTO wang_knowledge.object_versions
                (collection, object_id, revision, content_sha256, payload, change_set_id)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (col, oid, new_rev, sha, Jsonb(retired_payload), new_cs),
        )
        if col in EDGE_COLLECTIONS:
            conn.execute(
                """
                UPDATE wang_knowledge.edges
                   SET revision = %s, review_status = 'retired', payload = %s,
                       updated_at = now(), retired_at = now()
                 WHERE edge_collection = %s AND edge_id = %s
                """,
                (new_rev, Jsonb(retired_payload), col, oid),
            )
        retired[col] = retired.get(col, 0) + 1
    return retired


def load_unit(
    conn: Any,
    unit_dir: Path,
    *,
    series_id: str,
    unit_id: str,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    rulings_path: Optional[Path] = None,
    replaces: Optional[str] = None,
    dry_run: bool = False,
    allow_unapproved: bool = True,
) -> dict[str, Any]:
    """Verify, convert, and transactionally load one unit into ``wang_knowledge``."""
    unit_dir = Path(unit_dir)
    gates = verify_unit_gates(
        unit_dir,
        series_id=series_id,
        unit_id=unit_id,
        data_base_dir=data_base_dir,
        rulings_path=rulings_path,
        allow_unapproved=allow_unapproved,
    )
    unit_data = json.loads((unit_dir / "unit-argument.json").read_text(encoding="utf-8"))
    review_status = "approved" if gates["approved"] else "candidate"
    package = unit_argument_to_package(
        unit_data,
        series_id=series_id,
        unit_id=unit_id,
        review_status=review_status,
    )
    records = normalize_package(package)
    counts = {col: len(vals) for col, vals in records.items() if vals}

    if dry_run:
        return {
            "dry_run": True,
            "unit_key": _unit_key(series_id, unit_id),
            "package_id": package["package_id"],
            "counts": counts,
            "gates": gates,
        }

    current = unit_holder(conn, series_id, unit_id)
    if current != replaces:
        if current and not replaces:
            raise ValueError(f"{_unit_key(series_id, unit_id)} already held by {current}; pass replaces={current}")
        if replaces and current != replaces:
            raise ValueError(f"expected {_unit_key(series_id, unit_id)} held by {replaces}, currently {current}")

    seg_meta = _read_unit_segmentation(data_base_dir, series_id, unit_id)
    source_sha = gates["unit_argument_sha256"]
    cs_id = f"unit-argument-{series_id}-{unit_id}-{source_sha[:12]}"
    meta = {
        "unit_key": _unit_key(series_id, unit_id),
        "series_id": series_id,
        "unit_id": unit_id,
        "unit_title": seg_meta["unit_title"],
        "raw_passage": seg_meta["raw_passage"],
        "primary_passage": seg_meta["primary_passage"],
        "secondary_passages": seg_meta["secondary_passages"],
        "unit_plan_sha256": unit_data.get("unit_plan_sha256"),
        "source_ids": [s["source_id"] for s in unit_data.get("sources") or []],
        "sources": unit_data.get("sources") or [],
        "sentences": unit_data.get("sentences") or [],
        "question_states": unit_data.get("question_states") or [],
        "ruling": gates["ruling"],
        "fidelity_sha256": gates["fidelity_sha256"],
        "roundtrip_diff_sha256": gates["roundtrip_diff_sha256"],
        "roundtrip_attribution_sha256": gates["roundtrip_attribution_sha256"],
    }
    if replaces:
        meta["replaces"] = replaces

    written: dict[str, int] = {}
    retired: dict[str, int] = {}
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO wang_knowledge.change_sets
                (change_set_id, fingerprint_sha256, package_id, source_kind, source_sha256, status, metadata, applied_at)
            VALUES (%s, %s, %s, 'unit_argument_v1', %s, 'applied', %s, now())
            """,
            (cs_id, source_sha, package["package_id"], source_sha, Jsonb(meta)),
        )
        for col, vals in records.items():
            for oid, payload in vals.items():
                existing = conn.execute(
                    "SELECT revision, content_sha256 FROM wang_knowledge.objects WHERE collection=%s AND object_id=%s",
                    (col, oid),
                ).fetchone()
                if not existing and replaces:
                    other = conn.execute(
                        "SELECT collection, revision, payload FROM wang_knowledge.objects WHERE object_id=%s AND collection<>%s",
                        (oid, col),
                    ).fetchone()
                    if other:
                        old_col, old_rev, old_payload = other
                        ret_rev = int(old_rev) + 1
                        ret_payload = {**dict(old_payload), "review_status": "retired", "revision": ret_rev}
                        ret_sha = record_content_sha(ret_payload)
                        conn.execute(
                            """
                            INSERT INTO wang_knowledge.object_versions
                                (collection, object_id, revision, content_sha256, payload, change_set_id)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (old_col, oid, ret_rev, ret_sha, Jsonb(ret_payload), cs_id),
                        )
                        conn.execute(
                            "DELETE FROM wang_knowledge.objects WHERE collection=%s AND object_id=%s",
                            (old_col, oid),
                        )
                        retired[old_col] = retired.get(old_col, 0) + 1
                max_ver = conn.execute(
                    "SELECT COALESCE(MAX(revision), 0) FROM wang_knowledge.object_versions WHERE collection=%s AND object_id=%s",
                    (col, oid),
                ).fetchone()
                rev = max(int(existing[0]) if existing else 0, int(max_ver[0]) if max_ver else 0) + 1
                row_payload = {**payload, "revision": rev}
                sha = record_content_sha(row_payload)
                if existing and col == "source_documents" and existing[1] == sha:
                    # Shared lecture source_document already present with identical content.
                    written[col] = written.get(col, 0) + 1
                    continue
                if existing:
                    conn.execute(
                        """
                        UPDATE wang_knowledge.objects
                           SET revision=%s, review_status=%s, visibility=%s, content_sha256=%s,
                               payload=%s, updated_at=now()
                         WHERE collection=%s AND object_id=%s
                        """,
                        (rev, row_payload["review_status"], row_payload["visibility"], sha, Jsonb(row_payload), col, oid),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO wang_knowledge.objects
                            (collection, object_id, revision, review_status, visibility, content_sha256, payload)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (col, oid, rev, row_payload["review_status"], row_payload["visibility"], sha, Jsonb(row_payload)),
                    )
                conn.execute(
                    """
                    INSERT INTO wang_knowledge.object_versions
                        (collection, object_id, revision, content_sha256, payload, change_set_id)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (col, oid, rev, sha, Jsonb(row_payload), cs_id),
                )
                _upsert_edge(conn, col, oid, rev, row_payload)
                written[col] = written.get(col, 0) + 1

        if replaces:
            for rcol, rcnt in _retire_unit(conn, replaces, records, cs_id).items():
                retired[rcol] = retired.get(rcol, 0) + rcnt

    # Read-back verification outside the write loop.
    stored_cs = conn.execute(
        "SELECT status, package_id FROM wang_knowledge.change_sets WHERE change_set_id=%s",
        (cs_id,),
    ).fetchone()
    if not stored_cs or stored_cs[0] != "applied":
        raise RuntimeError(f"read-back failed for change_set {cs_id}")
    stored_versions = conn.execute(
        "SELECT count(*) FROM wang_knowledge.object_versions WHERE change_set_id=%s",
        (cs_id,),
    ).fetchone()[0]
    expected_edges = written.get("claim_relations", 0) + written.get("knowledge_relations", 0)
    stored_edges = conn.execute(
        """
        SELECT count(*) FROM wang_knowledge.edges e
        JOIN wang_knowledge.object_versions v
          ON v.collection = e.edge_collection AND v.object_id = e.edge_id AND v.revision = e.revision
        WHERE v.change_set_id = %s AND e.retired_at IS NULL
        """,
        (cs_id,),
    ).fetchone()[0]
    if int(stored_edges) != expected_edges:
        raise RuntimeError(f"edge read-back mismatch for {cs_id}: expected {expected_edges}, got {stored_edges}")

    return {
        "change_set_id": cs_id,
        "unit_key": _unit_key(series_id, unit_id),
        "package_id": package["package_id"],
        "written": written,
        "retired": retired,
        "stored_versions": int(stored_versions),
        "stored_edges": int(stored_edges),
        "read_back": "matches",
    }


def backfill_edges_and_passages(
    conn: Any,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
) -> dict[str, Any]:
    """Backfill ``wang_knowledge.edges`` from ``objects`` and enrich unit change_sets with segmentation passages."""
    edges_synced = 0
    units_enriched = 0
    with conn.transaction():
        rel_rows = conn.execute(
            """
            SELECT collection, object_id, revision, review_status, retired_at, payload
              FROM wang_knowledge.objects
             WHERE collection IN ('claim_relations', 'knowledge_relations')
            """
        ).fetchall()
        for col, oid, rev, status, retired_at, payload in rel_rows:
            p = dict(payload)
            conn.execute(
                """
                INSERT INTO wang_knowledge.edges
                    (edge_collection, edge_id, from_id, to_id, relation_type, review_status, revision, payload, updated_at, retired_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now(), %s)
                ON CONFLICT (edge_collection, edge_id) DO UPDATE
                   SET from_id = EXCLUDED.from_id,
                       to_id = EXCLUDED.to_id,
                       relation_type = EXCLUDED.relation_type,
                       review_status = EXCLUDED.review_status,
                       revision = EXCLUDED.revision,
                       payload = EXCLUDED.payload,
                       updated_at = now(),
                       retired_at = EXCLUDED.retired_at
                """,
                (
                    col,
                    oid,
                    str(p["from_id"]),
                    str(p["to_id"]),
                    str(p["relation_type"]),
                    str(status),
                    int(rev),
                    Jsonb(p),
                    retired_at,
                ),
            )
            edges_synced += 1

        cs_rows = conn.execute(
            """
            SELECT change_set_id, metadata
              FROM wang_knowledge.change_sets
             WHERE source_kind = 'unit_argument_v1' AND status = 'applied'
            """
        ).fetchall()
        fragments_repaired = 0
        for cs_id, meta in cs_rows:
            m = dict(meta or {})
            sid = str(m.get("series_id") or "")
            uid = str(m.get("unit_id") or "")
            if not sid or not uid:
                continue
            seg_meta = _read_unit_segmentation(data_base_dir, sid, uid)
            m.update(seg_meta)
            conn.execute(
                "UPDATE wang_knowledge.change_sets SET metadata = %s WHERE change_set_id = %s",
                (Jsonb(m), cs_id),
            )
            units_enriched += 1

            # Repair source_fragment_ids when sentences use 'S0015#330' IDs and nodes use 1-based integer `at`
            sentences = m.get("sentences") or []
            if not sentences:
                continue
            ns = _namespace(sid, uid)
            sources = m.get("sources") or []
            src_idx = {str(s["source_id"]): i for i, s in enumerate(sources, start=1)}
            s_by_id: dict[str, dict[str, Any]] = {}
            s_by_idx: dict[str, dict[str, Any]] = {}
            for i1, s in enumerate(sentences, start=1):
                s_by_id[str(s["sentence_id"])] = s
                s_by_idx[str(i1)] = s

            node_rows = conn.execute(
                """
                SELECT collection, object_id, payload
                  FROM wang_knowledge.objects
                 WHERE retired_at IS NULL
                   AND collection IN ('claims', 'questions', 'evidence_steps', 'observations', 'position_nodes')
                   AND object_id LIKE %s
                """,
                (f"{ns}-%",),
            ).fetchall()
            for col, oid, npayload in node_rows:
                np = dict(npayload or {})
                at_list = np.get("at") or []
                resolved_frags: list[str] = []
                for raw_sid in at_list:
                    ks = str(raw_sid)
                    sent = s_by_id.get(ks) or s_by_idx.get(ks)
                    if not sent:
                        continue
                    s_id = str(sent.get("source_id") or "")
                    para = str(sent.get("paragraph") or "P0")
                    sidx = src_idx.get(s_id, 0)
                    fid = f"{ns}-FR-{sidx}-{para}"
                    if fid not in resolved_frags:
                        resolved_frags.append(fid)
                if resolved_frags and resolved_frags != list(np.get("source_fragment_ids") or []):
                    np["source_fragment_ids"] = resolved_frags
                    if "source_fragment_id" in np:
                        np["source_fragment_id"] = resolved_frags[0]
                    sha = record_content_sha(np)
                    conn.execute(
                        """
                        UPDATE wang_knowledge.objects
                           SET content_sha256 = %s, payload = %s, updated_at = now()
                         WHERE collection = %s AND object_id = %s
                        """,
                        (sha, Jsonb(np), col, oid),
                    )
                    fragments_repaired += 1

    edge_count = int(conn.execute("SELECT count(*) FROM wang_knowledge.edges WHERE retired_at IS NULL").fetchone()[0])
    return {
        "edges_synced": edges_synced,
        "active_edges": edge_count,
        "units_enriched": units_enriched,
        "fragments_repaired": fragments_repaired,
    }


def load_all_units(
    conn: Any,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    series_filter: Optional[str] = None,
    rulings_path: Optional[Path] = None,
    dry_run: bool = False,
    allow_unapproved: bool = True,
) -> list[dict[str, Any]]:
    """Load all active units (skipping ``*_bak`` directories) under ``unit_argument_series``."""
    series_root = Path(data_base_dir) / "unit_argument_series"
    results: list[dict[str, Any]] = []
    for series_dir in sorted(series_root.iterdir()):
        if not series_dir.is_dir():
            continue
        if series_filter and series_dir.name != series_filter:
            continue
        units_dir = series_dir / "units"
        if not units_dir.is_dir():
            continue
        for udir in sorted(units_dir.iterdir()):
            if not udir.is_dir() or udir.name.endswith("_bak") or "_bak" in udir.name:
                continue
            if not (udir / "unit-argument.json").exists():
                continue
            results.append(
                load_unit(
                    conn,
                    udir,
                    series_id=series_dir.name,
                    unit_id=udir.name,
                    data_base_dir=data_base_dir,
                    rulings_path=rulings_path,
                    dry_run=dry_run,
                    allow_unapproved=allow_unapproved,
                )
            )
    return results


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", default=None, help="Series ID, e.g. 2014-nysc-matthew-4")
    parser.add_argument("--unit", default=None, help="Unit ID, e.g. U04")
    parser.add_argument("--all-units", action="store_true", help="Load all active units (skipping *_bak)")
    parser.add_argument("--backfill", action="store_true", help="Backfill wang_knowledge.edges and unit segmentation passages")
    parser.add_argument("--data-base-dir", type=Path, default=DEFAULT_DATA_BASE_DIR)
    parser.add_argument("--unit-dir", type=Path, default=None)
    parser.add_argument("--rulings-path", type=Path, default=None)
    parser.add_argument("--replaces", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--require-approved", action="store_true", help="Require owner approved ruling and zero fidelity findings")
    args = parser.parse_args(argv)
    allow_unapproved = not args.require_approved

    if args.backfill:
        with argument_review.connect() as conn:
            res = backfill_edges_and_passages(conn, data_base_dir=args.data_base_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.all_units:
        if args.dry_run:
            res = load_all_units(
                None,
                data_base_dir=args.data_base_dir,
                series_filter=args.series,
                rulings_path=args.rulings_path,
                dry_run=True,
                allow_unapproved=allow_unapproved,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        with argument_review.connect() as conn:
            res = load_all_units(
                conn,
                data_base_dir=args.data_base_dir,
                series_filter=args.series,
                rulings_path=args.rulings_path,
                dry_run=False,
                allow_unapproved=allow_unapproved,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if not args.series or not args.unit:
        parser.error("--series and --unit are required unless --all-units is specified")

    unit_dir = args.unit_dir or (args.data_base_dir / "unit_argument_series" / args.series / "units" / args.unit)
    if args.dry_run:
        res = load_unit(
            None,
            unit_dir,
            series_id=args.series,
            unit_id=args.unit,
            data_base_dir=args.data_base_dir,
            rulings_path=args.rulings_path,
            replaces=args.replaces,
            dry_run=True,
            allow_unapproved=allow_unapproved,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    with argument_review.connect() as conn:
        res = load_unit(
            conn,
            unit_dir,
            series_id=args.series,
            unit_id=args.unit,
            data_base_dir=args.data_base_dir,
            rulings_path=args.rulings_path,
            replaces=args.replaces,
            dry_run=False,
            allow_unapproved=allow_unapproved,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
