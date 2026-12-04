"""Deterministically merge source-scoped knowledge packages for joint review.

This module does not synthesize, deduplicate, or approve claims.  It only
combines already validated packages and verifies that every ID and endpoint
remains unambiguous before an AI reviewer sees the cross-source collection.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


MERGED_COLLECTIONS = (
    "source_documents",
    "source_fragments",
    "questions",
    "position_nodes",
    "observations",
    "evidence_steps",
    "claims",
    "knowledge_relations",
    "claim_relations",
)

ID_FIELDS = {
    "source_documents": "source_id",
    "source_fragments": "fragment_id",
    "questions": "question_id",
    "position_nodes": "position_id",
    "observations": "observation_id",
    "evidence_steps": "evidence_step_id",
    "claims": "claim_id",
    "knowledge_relations": "relation_id",
    "claim_relations": "claim_relation_id",
}


class KnowledgePackageMergeError(ValueError):
    pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ids(rows: list[dict[str, Any]], field: str, label: str) -> set[str]:
    values = [str(row.get(field) or "") for row in rows]
    if not all(values):
        raise KnowledgePackageMergeError(f"{label}: missing {field}")
    if len(values) != len(set(values)):
        raise KnowledgePackageMergeError(f"{label}: duplicate {field}")
    return set(values)


def _reference_ids(row: dict[str, Any], field: str, owner: str) -> set[str]:
    """Return one reference set without hiding repeated edges in an array."""

    values = [str(value) for value in row.get(field) or []]
    if len(values) != len(set(values)):
        raise KnowledgePackageMergeError(
            f"{owner}: duplicate references in {field}"
        )
    return set(values)


def _validate_native_slide_fragment(row: dict[str, Any]) -> None:
    """A native slide fragment names its event and material; Markdown must hash to its own text."""
    fid = row["fragment_id"]
    payload_sha = str(row.get("visual_payload_sha256") or "")
    if not row.get("visual_event_id") or not row.get("visual_material_sha256") or len(payload_sha) != 64:
        raise KnowledgePackageMergeError(f"{fid}: native slide fragment lacks its event or material version")
    if row["visual_input_form"] == "reviewed_markdown":
        text = str(row.get("verbatim_excerpt") or "")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != payload_sha:
            raise KnowledgePackageMergeError(f"{fid}: slide Markdown does not match its version hash")
    elif not row.get("visual_asset_id"):
        raise KnowledgePackageMergeError(f"{fid}: slide PNG fragment lacks its asset")


def validate_merged_package(package: dict[str, Any], *, native_relations: bool = False,
                            external_reference_records: dict[str, list[dict[str, Any]]] | None = None) -> None:
    """Validate local rows; compiled views may supply SQL-resolved node identities.

    External projections establish identity and reciprocal links, never content
    review or import authority. Resolve them independently of the package;
    ordinary merges remain closed and do not trust embedded reference metadata.
    """
    ids = {
        name: _ids(list(package.get(name) or []), field, name)
        for name, field in ID_FIELDS.items()
    }
    local_ids={name:set(values) for name,values in ids.items()}
    for collection, rows in (external_reference_records or {}).items():
        if collection not in {'claims','evidence_steps','observations','questions','position_nodes'}:
            raise KnowledgePackageMergeError('external references must be explicit semantic node identities')
        values=_ids(rows,ID_FIELDS[collection],collection)
        if values & local_ids[collection]:raise KnowledgePackageMergeError('external reference duplicates a local node')
        ids[collection] |= values
    id_owners: dict[str, str] = {}
    collisions: list[str] = []
    for collection, values in ids.items():
        for value in values:
            prior = id_owners.setdefault(value, collection)
            if prior != collection:
                collisions.append(f"{value} ({prior}, {collection})")
    if collisions:
        raise KnowledgePackageMergeError(
            "record IDs must be globally unique: " + ", ".join(sorted(collisions))
        )
    source_ids = ids["source_documents"]
    source_documents = {
        str(row["source_id"]): row for row in package.get("source_documents", [])
    }
    fragment_ids = ids["source_fragments"]
    evidence_ids = ids["evidence_steps"]
    claim_ids = ids["claims"]
    position_ids = ids["position_nodes"]
    observation_ids = ids["observations"]

    for row in package.get("source_fragments", []):
        source_id = str(row.get("source_id") or "")
        if source_id not in source_ids:
            raise KnowledgePackageMergeError(
                f"{row['fragment_id']}: unknown source_id {row.get('source_id')}"
            )
        source = source_documents[source_id]
        expected_source_sha = str(
            source.get("source_body_sha256") or source.get("source_sha256") or ""
        )
        if expected_source_sha and str(row.get("source_sha256") or "") != expected_source_sha:
            raise KnowledgePackageMergeError(
                f"{row['fragment_id']}: fragment source generation does not match "
                f"SourceDocument {source_id}"
            )
        if str(row.get("source_modality") or "spoken") != "visual":
            continue
        if row.get("visual_input_form") in {"reviewed_markdown", "original_png"}:
            _validate_native_slide_fragment(row)
            continue
        locator = str(row.get("visual_locator") or row.get("paragraph_key") or "")
        visual_matches = [
            value
            for value in source.get("visual_sources") or []
            if str(value.get("locator") or "") == locator
        ]
        if len(visual_matches) != 1:
            raise KnowledgePackageMergeError(
                f"{row['fragment_id']}: visual locator {locator!r} must resolve "
                f"exactly once in SourceDocument {source_id}"
            )
        visual = visual_matches[0]
        if str(row.get("visual_block_sha256") or "") != str(
            visual.get("raw_sha256") or ""
        ):
            raise KnowledgePackageMergeError(
                f"{row['fragment_id']}: visual fragment SHA does not match "
                f"SourceDocument visual source {locator}"
            )
        if source.get("visual_source_assets"):
            if str(visual.get("binding_kind") or "") != "linked_svg_asset":
                raise KnowledgePackageMergeError(
                    f"{row['fragment_id']}: linked visual source lacks an explicit "
                    "SVG asset binding"
                )
            visual_path = str(visual.get("source_path") or "")
            visual_file_sha = str(visual.get("source_file_sha256") or "")
            if not visual_path or not visual_file_sha:
                raise KnowledgePackageMergeError(
                    f"{row['fragment_id']}: linked visual source lacks SVG path or SHA"
                )
            if (
                str(row.get("visual_source_path") or "") != visual_path
                or str(row.get("visual_source_file_sha256") or "")
                != visual_file_sha
            ):
                raise KnowledgePackageMergeError(
                    f"{row['fragment_id']}: visual fragment does not point to its "
                    "exact SVG source file"
                )
    for collection in ("questions", "position_nodes", "observations", "evidence_steps"):
        for row in package.get(collection, []):
            referenced_fragments = _reference_ids(
                row,
                "source_fragment_ids",
                f"{collection}/{row[ID_FIELDS[collection]]}",
            )
            if row.get("source_fragment_id"):
                referenced_fragments.add(str(row["source_fragment_id"]))
            missing = referenced_fragments - fragment_ids
            if missing:
                raise KnowledgePackageMergeError(
                    f"{collection}/{row[ID_FIELDS[collection]]}: unknown fragments {sorted(missing)}"
                )
    for row in package.get("questions", []):
        missing = _reference_ids(
            row, "answer_claim_ids", row["question_id"]
        ) - claim_ids
        if missing:
            raise KnowledgePackageMergeError(
                f"{row['question_id']}: unknown answer claims {sorted(missing)}"
            )
    for row in package.get("evidence_steps", []):
        missing = _reference_ids(
            row, "produced_claim_ids", row["evidence_step_id"]
        ) - claim_ids
        if missing:
            raise KnowledgePackageMergeError(
                f"{row['evidence_step_id']}: unknown produced claims {sorted(missing)}"
            )
    for row in package.get("claims", []):
        missing_evidence = _reference_ids(
            row, "evidence_step_ids", row["claim_id"]
        ) - evidence_ids
        missing_positions = _reference_ids(
            row, "opposed_position_ids", row["claim_id"]
        ) - position_ids
        if missing_evidence:
            raise KnowledgePackageMergeError(
                f"{row['claim_id']}: unknown evidence {sorted(missing_evidence)}"
            )
        if missing_positions:
            raise KnowledgePackageMergeError(
                f"{row['claim_id']}: unknown positions {sorted(missing_positions)}"
            )
    superseded_targets = {
        str(row["claim_id"]): str(row.get("superseded_by") or "")
        for row in package.get("claims", [])
        if row.get("superseded_by")
    }
    for claim_id, survivor_id in superseded_targets.items():
        if survivor_id not in claim_ids:
            raise KnowledgePackageMergeError(
                f"{claim_id}: unknown superseded_by target {survivor_id}"
            )
        if survivor_id == claim_id:
            raise KnowledgePackageMergeError(
                f"{claim_id}: claim cannot supersede itself"
            )
        if survivor_id in superseded_targets:
            raise KnowledgePackageMergeError(
                f"{claim_id}: superseded survivor {survivor_id} is not live"
            )

    # These are two stored projections of one many-to-many ``used_for`` link,
    # not independent hints.  Checking only endpoint existence let a Claim
    # consume an EvidenceStep that did not name it, while the EvidenceStep
    # simultaneously claimed to serve a different conclusion.  Downstream
    # route and publication consumers then saw different graphs depending on
    # which direction they traversed.
    claim_evidence_pairs = {
        (str(claim["claim_id"]), str(evidence_id))
        for claim in package.get("claims", [])
        for evidence_id in claim.get("evidence_step_ids") or []
    }
    evidence_claim_pairs = {
        (str(claim_id), str(evidence["evidence_step_id"]))
        for evidence in package.get("evidence_steps", [])
        for claim_id in evidence.get("produced_claim_ids") or []
    }
    claim_evidence_pairs.update((str(row['claim_id']),eid)
        for row in (external_reference_records or {}).get('claims',[])
        for eid in _reference_ids(row,'evidence_step_ids',row['claim_id'])
        if eid in local_ids['evidence_steps'])
    evidence_claim_pairs.update((cid,str(row['evidence_step_id']))
        for row in (external_reference_records or {}).get('evidence_steps',[])
        for cid in _reference_ids(row,'produced_claim_ids',row['evidence_step_id'])
        if cid in local_ids['claims'])
    if claim_evidence_pairs != evidence_claim_pairs:
        claim_only = sorted(claim_evidence_pairs - evidence_claim_pairs)
        evidence_only = sorted(evidence_claim_pairs - claim_evidence_pairs)
        raise KnowledgePackageMergeError(
            "claim/evidence bindings must be reciprocal; "
            f"claim_only={claim_only}, evidence_only={evidence_only}"
        )
    # An evidence relation may reason from an observation to an evidence step.
    # Treating both endpoints as evidence rejected every normal detailed package
    # that preserved a load-bearing observation, even though extraction's own
    # schema and validator require that relation.
    semantic_edges: dict[tuple[str, str, str, str], str] = {}

    def validate_edge_identity(
        collection: str, edge_id: str, row: dict[str, Any]
    ) -> tuple[str, str]:
        from_id = str(row.get("from_id") or "")
        to_id = str(row.get("to_id") or "")
        relation_type = str(row.get("relation_type") or "").strip()
        if not from_id or not to_id:
            raise KnowledgePackageMergeError(
                f"{collection}/{edge_id}: empty endpoint"
            )
        if from_id == to_id:
            raise KnowledgePackageMergeError(
                f"{collection}/{edge_id}: relation cannot point to itself"
            )
        if not relation_type:
            raise KnowledgePackageMergeError(
                f"{collection}/{edge_id}: missing relation_type"
            )
        signature = (collection, from_id, to_id, relation_type)
        prior = semantic_edges.setdefault(signature, edge_id)
        if prior != edge_id:
            raise KnowledgePackageMergeError(
                f"{collection}: duplicate semantic relation {prior} and {edge_id} "
                f"both name {from_id}->{to_id} ({relation_type})"
            )
        return from_id, to_id

    for row in package.get("knowledge_relations", []):
        relation_id = str(row.get("relation_id") or "")
        from_id, to_id = validate_edge_identity(
            "knowledge_relations", relation_id, row
        )
        native_nodes = evidence_ids | observation_ids | claim_ids | position_ids | ids["questions"]
        missing_from = {str(row.get("from_id") or "")} - (native_nodes if native_relations else evidence_ids | observation_ids)
        missing_to = {str(row.get("to_id") or "")} - (native_nodes if native_relations else evidence_ids)
        if missing_from or missing_to:
            raise KnowledgePackageMergeError(
                f"knowledge_relations/{row[ID_FIELDS['knowledge_relations']]}: "
                f"unknown endpoints {sorted(missing_from | missing_to)}"
            )
    for row in package.get("claim_relations", []):
        relation_id = str(row.get("claim_relation_id") or "")
        from_id, to_id = validate_edge_identity(
            "claim_relations", relation_id, row
        )
        missing = {from_id, to_id} - claim_ids
        if missing:
            raise KnowledgePackageMergeError(
                f"claim_relations/{row[ID_FIELDS['claim_relations']]}: "
                f"unknown endpoints {sorted(missing)}"
            )


def merge_packages(
    paths: list[Path],
    *,
    package_id: str,
    batch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not paths:
        raise KnowledgePackageMergeError("no packages selected")
    merged: dict[str, Any] = {
        "schema_version": "wang_shared_knowledge_review_batch_v1",
        "package_id": package_id,
        **{name: [] for name in MERGED_COLLECTIONS},
        "source_packages": [],
    }
    if batch is not None:
        merged["batch"] = dict(batch)
    for path in paths:
        package = json.loads(path.read_text(encoding="utf-8"))
        merged["source_packages"].append(
            {
                "path": str(path),
                "sha256": _sha256(path),
                "package_id": package.get("package_id"),
                "extraction": package.get("extraction") or {},
            }
        )
        for name in MERGED_COLLECTIONS:
            merged[name].extend(package.get(name) or [])
    validate_merged_package(merged)
    merged["summary"] = {
        f"{name}_count": len(merged[name]) for name in MERGED_COLLECTIONS
    }
    return merged
