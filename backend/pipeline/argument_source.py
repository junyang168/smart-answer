"""Decoupled sermon source API contract (``argument-source-package.v1``) for the argument layer."""
from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.api.sc_api.transcript_review import ReviewError, ReviewStore, digest, file_hash
from backend.pipeline.source_projection import (
    SourceProjection,
    VisualSourceBlock,
    visual_source_blocks,
    is_editorial_row,
    live_text,
    spoken_source_rows,
)

SCHEMA_VERSION = "argument-source-package.v1"


def _sha256_json(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_argument_source_package(
    root: Path,
    item: str,
    *,
    require_confirmed_visuals: bool = True,
) -> dict[str, Any]:
    """Compile spoken paragraphs and attested white-background SVG slides into a storage-independent package."""
    store = ReviewStore(root)
    rows, context = store.load(item)
    bindings = context.get("paragraph_bindings") or {}
    timing_states = (context.get("timing_quality") or {}).get("paragraph_states") or {}
    source_holds = (context.get("timing_quality") or {}).get("source_holds") or {}

    paragraphs: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or is_editorial_row(row):
            continue
        text = str(row.get("text") or "").strip()
        if not text or (text.startswith("##") and str(row.get("index")) not in bindings):
            continue
        pid = str(row.get("index"))
        tb = bindings.get(pid)
        paragraphs.append({
            "paragraph_id": pid,
            "start_ms": int(tb["start_ms"]) if tb and isinstance(tb.get("start_ms"), (int, float)) else None,
            "end_ms": int(tb["end_ms"]) if tb and isinstance(tb.get("end_ms"), (int, float)) else None,
            "text": text,
            **({"source_hold": source_holds[pid]} if pid in source_holds and source_holds[pid].get("reason") == "transcript_content_ambiguity" else {}),
            "timing_status": "withheld" if pid in source_holds else (timing_states.get(pid) or {}).get("status", "qualified" if tb else "unresolved"),
        })

    occurrences = context.get("occurrences") or {}
    visual_assets = context.get("visual_assets") or {}
    native_assets = {aid for aid, asset in visual_assets.items() if asset.get("source_material")}
    native = {}
    if native_assets:
        from backend.pipeline.slide_material_source import build_slide_material_package

        package = build_slide_material_package(root, item)
        paths = {
            event["png_asset"]["href"]: visual_assets[event["asset_id"]]["image"]
            for event in package["events"] if event["asset_id"] in native_assets
            and event["input_form"] == "original_png"
        }
        native = project_slide_source_package(
            package, item=item, editor_version=digest(store.document_value(rows, context)),
            visible_paragraphs={str(row["index"]): row["text"] for row in spoken_source_rows(rows)},
            read_png=lambda href: (Path(root) / paths[href]).read_bytes(),
        )
        for event in native["events"]:
            if "png" in event:
                event["png_base64"] = base64.b64encode(event.pop("png")).decode("ascii")
    reviews = context.get("reviews") or {}
    visual_blocks: list[dict[str, Any]] = []
    pending_visual_blocks: list[dict[str, Any]] = []
    attestations: dict[str, str] = {}
    excluded_hidden_count = 0

    for ordinal, group in enumerate(context.get("groups") or []):
        if group.get("hidden"):
            excluded_hidden_count += 1
            continue
        para_id = group.get("before_paragraph_id")
        if not para_id:
            continue
        sid = group.get("slide_id")
        occ = occurrences.get(sid)
        if not occ:
            continue
        aid = occ.get("asset_id")
        asset = visual_assets.get(aid)
        if not asset or any(occurrences.get(sid, {}).get("asset_id") in native_assets
                            for sid in group.get("member_ids", [sid])):
            continue

        img_rel = asset.get("image")
        if not img_rel or not (Path(root) / img_rel).is_file() or file_hash(Path(root) / img_rel) != asset.get("image_sha256"):
            raise ReviewError(409, f"原圖雜湊驗證失敗：{aid}")

        svg_rel = asset.get("svg_path")
        if not svg_rel:
            continue
        svg_path = Path(root) / svg_rel
        if not svg_path.exists():
            raise ReviewError(404, f"找不到白底 SVG：{aid}")
        svg_bytes = svg_path.read_bytes()
        actual_svg_sha = hashlib.sha256(svg_bytes).hexdigest()
        if actual_svg_sha != asset.get("svg_sha256"):
            raise ReviewError(409, f"白底 SVG 雜湊驗證失敗：{aid}")

        svg_xml = svg_bytes.decode("utf-8")
        locator = f"visual:{group['id']}:{aid}"
        parsed = visual_source_blocks(svg_xml, segment_index=str(para_id))
        if not parsed:
            raise ReviewError(422, f"SVG 無法解析（{aid}）：找不到 <svg> 區塊")
        block = parsed[0]
        if len(parsed) != 1 or not block.readable or not block.facts:
            raise ReviewError(422, f"SVG 無法解析（{aid}）：{block.parse_error}")

        review = reviews.get(f"g:{group['id']}") or {}
        is_confirmed = review.get("decision") == "confirmed"
        entry = {
            "locator": locator,
            "group_id": group["id"],
            "asset_id": aid,
            "before_paragraph_id": str(para_id),
            "ordinal": ordinal,
            "time_ms": occ.get("time_ms"),
            "source_modality": "visual",
            "image_sha256": asset["image_sha256"],
            "svg_path": svg_rel,
            "svg_sha256": actual_svg_sha,
            "svg_xml": svg_xml,
            "visible_text": asset.get("visible_text") or "",
            "visual_facts": list(block.facts),
            "canonical_sha256": block.canonical_sha256,
            "reason": group.get("reason") or "",
            "confirmed": is_confirmed,
            "needs_review": bool(group.get("needs_review")),
        }
        if is_confirmed or not require_confirmed_visuals:
            visual_blocks.append(entry)
            attestations[locator] = actual_svg_sha
        else:
            pending_visual_blocks.append(entry)

    body_sha = _sha256_json(paragraphs)
    visual_sha = _sha256_json([
        {"locator": b["locator"], "svg_sha256": b["svg_sha256"], "before_paragraph_id": b["before_paragraph_id"]}
        for b in visual_blocks
    ]) if visual_blocks else None

    return {
        "schema_version": SCHEMA_VERSION,
        "item": item,
        **({"native_slides": native} if native else {}),
        "source_body_sha256": body_sha,
        "visual_content_sha256": visual_sha,
        "paragraphs": paragraphs,
        "visual_blocks": visual_blocks,
        "pending_visual_blocks": pending_visual_blocks,
        "visual_source_attestations": attestations,
        "stats": {
            "paragraph_count": len(paragraphs),
            "admitted_visual_count": len(visual_blocks),
            "pending_visual_count": len(pending_visual_blocks),
            "excluded_hidden_count": excluded_hidden_count,
        },
    }


def project_argument_source(package: dict[str, Any]) -> SourceProjection:
    """Adapt an ``argument-source-package.v1`` payload into a ``SourceProjection`` for the argument layer."""
    if package.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported argument source schema: {package.get('schema_version')}")
    paragraph_keys = {p["paragraph_id"]: f"S{i:04d}" for i, p in enumerate(package["paragraphs"], 1)}
    if len(paragraph_keys) != len(package["paragraphs"]):
        raise ValueError("duplicate paragraph_id in argument source")
    if _sha256_json(package["paragraphs"]) != package["source_body_sha256"]:
        raise ValueError("argument source paragraph hash mismatch")
    for block in package["visual_blocks"]:
        if block["before_paragraph_id"] not in paragraph_keys:
            raise ValueError(f"slide has no matching paragraph: {block['locator']}")
        if hashlib.sha256(block["svg_xml"].encode()).hexdigest() != block["svg_sha256"]:
            raise ValueError(f"argument source SVG hash mismatch: {block['locator']}")
    body_rows = tuple(
        {
            "index": p["paragraph_id"],
            "text": live_text(p["text"]),
            "start_ms": p["start_ms"],
            "end_ms": p["end_ms"],
            "timing_status": p["timing_status"],
            "start_time": (p["start_ms"] / 1000.0) if p["start_ms"] is not None else None,
            "end_time": (p["end_ms"] / 1000.0) if p["end_ms"] is not None else None,
        }
        for p in package["paragraphs"]
    )
    visuals = tuple(
        VisualSourceBlock(
            locator=b["locator"],
            segment_index=paragraph_keys[b["before_paragraph_id"]],
            source_segment_index=b["before_paragraph_id"],
            ordinal=b["ordinal"],
            char_start=0,
            char_end=0,
            raw_svg=b["svg_xml"],
            raw_sha256=b["svg_sha256"],
            canonical_sha256=b["canonical_sha256"],
            facts=tuple(b["visual_facts"]),
            source_path=b["svg_path"],
            source_file_sha256=b["svg_sha256"],
            binding_kind="sidecar_svg",
        )
        for b in package["visual_blocks"]
    )
    spoken_text_sha = hashlib.sha256("\n".join(r["text"] for r in body_rows).encode("utf-8")).hexdigest()
    return SourceProjection(
        body_rows=body_rows,
        spoken_rows=body_rows,
        headings=(),
        visual_blocks=visuals,
        spoken_text_sha256=spoken_text_sha,
        body_sha256=package["source_body_sha256"],
        visual_content_sha256=package["visual_content_sha256"],
        editorial_structure_sha256=_sha256_json([]),
        editorial_topology_sha256=_sha256_json([]),
    )


def project_slide_source_package(
    package: dict[str, Any], *, item: str, editor_version: str, visible_paragraphs: dict[str, str],
    read_png: Callable[[str], bytes],
) -> dict[str, Any]:
    """Validate upstream slide material and select the only payload each event may supply."""
    if package["schema_version"] != "slide-source-package.v1" or package["item"] != item:
        raise ValueError("wrong slide package schema or sermon item")
    if package["editor_version"] != editor_version:
        raise ValueError("slide package Editor version mismatch")
    events = package["events"]
    if _sha256_json(events) != package["events_sha256"]:
        raise ValueError("slide event manifest hash mismatch")
    pending = package["pending_events"]
    seen = set()
    for event in [*events, *pending]:
        event_id = event["event_id"]
        if event["item"] != item or not event_id or event_id in seen:
            raise ValueError("wrong sermon item, empty ID, or duplicate slide event")
        seen.add(event_id)

    pending_fields = {"item", "event_id", "group_id", "asset_id", "source_version", "status"}
    for event in pending:
        if (event.keys() != pending_fields
                or event["source_version"] != package["editor_version"]
                or event["status"] not in {"pending_human", "pending_source_validation"}):
            raise ValueError("invalid pending slide event metadata")

    admitted, unbound = [], []
    for event in events:
        locator = event["event_id"]
        if event.get("hidden") or event.get("human_review") or event.get("uncertainties"):
            raise ValueError(f"unadmitted slide content in events: {locator}")
        if event.get("kind") == "legacy":
            continue  # The existing argument-source package owns historical SVG events.
        bindings = []
        for binding in event["paragraph_bindings"]:
            paragraph_id = binding["paragraph_id"]
            text = visible_paragraphs.get(paragraph_id)
            if (text is None or binding["text"] != text
                    or binding["text_sha256"] != hashlib.sha256(text.encode()).hexdigest()):
                raise ValueError(f"slide paragraph version mismatch: {locator}/{paragraph_id}")
            if binding["role"] == "aligned_paragraph_candidate":
                # The Editor retains paragraph IDs after the spoken text is soft-deleted.
                if text.strip():
                    bindings.append({"paragraph_id": paragraph_id, "text_sha256": binding["text_sha256"]})
            elif binding["role"] != "layout_anchor_only":
                raise ValueError(f"unsupported slide paragraph role: {locator}")
        if not bindings:
            unbound.append({
                "item": item, "event_id": locator, "time_ms": event["time_ms"],
                "material_sha256": event["material_sha256"],
                "status": "no_visible_explanation",
            })
            continue
        form = event["input_form"]
        if form == "reviewed_markdown":
            material = event["markdown"]
            text = material["text"]
            if not text.strip() or hashlib.sha256(text.encode()).hexdigest() != material["sha256"]:
                raise ValueError(f"slide Markdown hash mismatch or empty text: {locator}")
            payload = {"markdown": text, "payload_sha256": material["sha256"]}
        elif form == "original_png":
            asset = event["png_asset"]
            if asset["mime_type"] != "image/png" or asset["sha256"] != event["image_sha256"]:
                raise ValueError(f"slide PNG descriptor mismatch: {locator}")
            png = read_png(asset["href"])
            if (not png.startswith(b"\x89PNG\r\n\x1a\n")
                    or hashlib.sha256(png).hexdigest() != asset["sha256"]):
                raise ValueError(f"slide PNG bytes mismatch: {locator}")
            payload = {"png": png, "payload_sha256": asset["sha256"]}
        else:
            raise ValueError(f"unsupported admitted slide input form: {form}")
        admitted.append({
            "item": item, "event_id": locator, "asset_id": event["asset_id"],
            "time_ms": event["time_ms"], "capture_ms": event["capture_ms"],
            "before_paragraph_id": event["before_paragraph_id"], "paragraph_bindings": bindings,
            "input_form": form, "material_sha256": event["material_sha256"], **payload,
        })
    return {"editor_version": package["editor_version"], "events": admitted,
            "pending_events": [dict(event) for event in pending], "unbound_events": unbound}


def native_png_bytes(slide: dict[str, Any]) -> bytes:
    png = base64.b64decode(slide["png_base64"], validate=True)
    if hashlib.sha256(png).hexdigest() != slide["payload_sha256"]:
        raise ValueError(f"frozen slide PNG hash mismatch: {slide['event_id']}")
    return png


def native_slide_request(candidate: dict[str, Any], root: Path) -> tuple[list[dict], list[Path]]:
    """Return source-comparison metadata and the PNG attachments in request order."""
    from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write

    materials, paths = [], []
    for slide in candidate.get("native_slide_sources", []):
        materials.append({k: slide[k] for k in (
            "item", "locator", "time_ms", "input_form", "payload_sha256", "paragraph_bindings"
        )})
        if slide["input_form"] == "reviewed_markdown":
            text = slide["markdown"]
            if hashlib.sha256(text.encode()).hexdigest() != slide["payload_sha256"]:
                raise ValueError(f"frozen slide Markdown hash mismatch: {slide['locator']}")
            materials[-1]["markdown"] = text
        else:
            png = native_png_bytes(slide)
            path = root / "source-images" / f"{slide['payload_sha256']}.png"
            _atomic_artifact_write(path, png)
            paths.append(path.resolve())
            materials[-1]["attachment_index"] = len(paths)
    return materials, paths
