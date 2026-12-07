"""Two-pool batch scheduler and Phase 0 local prescanner for video slide extraction.

Phase 0 (``--phase prescan``) runs zero model calls: it freezes the inventory of all
video sermons that need ``original-png-markdown.v1`` slides (including legacy upgrades),
resolves every local video file + SHA-256, and runs ``sample_and_detect`` in a local
CPU pool so ``out/slides/`` is cached for subsequent Codex subscription stages.

Phase 1/2 (``--phase run``) pipelines local prescan into a strict 2-slot Codex
subscription pool running ``editor_slide_runner`` (``original-png-markdown.v1``) and
optional ``scripture_slide_references.install``.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

from backend.pipeline.original_slide_extraction import POLICY as ORIGINAL_PNG_POLICY
from backend.pipeline.slide_change_pilot import (
    file_sha,
    read_json,
    sample_and_detect,
    save_json,
)

DEFAULT_DATA_ROOT = Path("/opt/homebrew/var/www/church/web/data")
DEFAULT_OUT_ROOT = Path("/Volumes/Jun SSD/sermon-media-batches/slides-batch-v1")
DEFAULT_TRANSCRIPTION_MANIFEST = Path(
    "/Volumes/Jun SSD/sermon-media-batches/eval-v1-batch/batch_manifest.json"
)
DEFAULT_MEDIA_SEARCH_DIRS = (
    Path("/Volumes/Jun SSD/church-website-video"),
    Path("/Volumes/Jun SSD/Ruxin Share"),
    Path("/Volumes/Jun SSD/Ruixin"),
    Path("/Volumes/Jun SSD/HLC"),
    Path("/Volumes/Jun SSD/2019 年"),
)
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".mts", ".m4v", ".avi", ".webm"}
STATUS_PRIORITY = {"published": 0, "ready": 1, "assigned": 2, "processing": 3}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def item_slug(item: str) -> str:
    """Stable filesystem-safe folder name for a sermon item."""
    safe = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", item).strip("._") or "sermon"
    digest = hashlib.sha256(item.encode("utf-8")).hexdigest()[:8]
    return f"{safe[:64]}-{digest}"


def has_video_stream(video: Path) -> bool:
    """Return True if ffprobe finds at least one video stream in ``video``."""
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "default=nw=1:nk=1",
                str(video),
            ],
            text=True,
        ).strip()
        return out == "video"
    except Exception:
        return False


def probe_duration_seconds(video: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(video),
        ],
        text=True,
    ).strip()
    duration = float(out)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"Invalid video duration for {video}: {out!r}")
    return duration


def classify_existing_slides(context: dict[str, Any]) -> str:
    """Return 'current_png_markdown', 'legacy_slides', or 'none'."""
    visual_assets = context.get("visual_assets") or {}
    if not visual_assets:
        return "none"
    values = visual_assets.values() if isinstance(visual_assets, dict) else visual_assets
    if all(
        isinstance(v, dict)
        and isinstance(v.get("source_material"), dict)
        and v["source_material"].get("policy") == ORIGINAL_PNG_POLICY
        for v in values
    ):
        return "current_png_markdown"
    return "legacy_slides"


def _load_series_order(data_root: Path) -> tuple[dict[str, tuple[int, int, str, str]], list[str]]:
    """Map sermon item -> (series_idx, item_idx, series_id, series_title)."""
    path = data_root / "config" / "sermon_series.json"
    if not path.is_file():
        return {}, []
    raw = read_json(path)
    entries = raw if isinstance(raw, list) else raw.get("series", [])
    mapping: dict[str, tuple[int, int, str, str]] = {}
    order: list[str] = []
    for s_idx, series in enumerate(entries):
        sid = str(series.get("id") or series.get("series_id") or series.get("title") or f"series-{s_idx}")
        title = str(series.get("title") or sid)
        order.append(sid)
        for i_idx, member in enumerate(series.get("sermons") or series.get("items") or []):
            name = member if isinstance(member, str) else member.get("item")
            if name and name not in mapping:
                mapping[name] = (s_idx, i_idx, sid, title)
    return mapping, order


def _load_transcription_manifest(path: Path | None) -> dict[str, dict[str, Any]]:
    if not path or not path.is_file():
        return {}
    raw = read_json(path)
    items = raw.get("items") if isinstance(raw, dict) else raw
    result: dict[str, dict[str, Any]] = {}
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, dict) and entry.get("item"):
                result[str(entry["item"])] = entry
    return result


def _index_video_files(search_dirs: tuple[Path, ...]) -> tuple[dict[str, list[Path]], list[Path]]:
    by_name: dict[str, list[Path]] = {}
    all_files: list[Path] = []
    for root in search_dirs:
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                by_name.setdefault(p.name, []).append(p)
                all_files.append(p)
    return by_name, all_files


def _sha_for_cached(path: Path, cache: dict[Path, str]) -> str:
    resolved = path.resolve()
    if resolved not in cache:
        cache[resolved] = file_sha(resolved)
    return cache[resolved]


def resolve_video_path(
    *,
    item: str,
    review_dir: Path,
    context: dict[str, Any],
    source_record: dict[str, Any],
    manifest_entry: dict[str, Any],
    by_name: dict[str, list[Path]],
    all_files: list[Path],
    sha_cache: dict[Path, str],
) -> tuple[Path | None, str | None, str]:
    """Resolve local video file, its SHA-256, and resolution method."""
    expected_sha = context.get("source_video_sha256")
    expected_size = source_record.get("legacy_media_size")
    filename = source_record.get("legacy_media_filename") or context.get("legacy_media_filename") or ""

    # 1. Exact filename from source-record.json / context.json (required by editor_slide_runner when source-record sets legacy_media_filename)
    if filename and filename in by_name:
        candidates = by_name[filename]
        if expected_size:
            sized = [c for c in candidates if c.stat().st_size == expected_size]
            if sized:
                candidates = sized
        if expected_sha:
            for c in candidates:
                sha = _sha_for_cached(c, sha_cache)
                if sha == expected_sha:
                    return c, sha, "filename_and_sha"
        elif len(candidates) == 1:
            return candidates[0], _sha_for_cached(candidates[0], sha_cache), "filename_unique"

    # 2. Path from transcription batch_manifest.json
    m_path_str = manifest_entry.get("media_path") or manifest_entry.get("source_path")
    if m_path_str:
        m_path = Path(m_path_str)
        if m_path.is_file() and m_path.suffix.lower() in VIDEO_EXTENSIONS:
            if not filename or m_path.name == filename:
                sha = _sha_for_cached(m_path, sha_cache)
                if not expected_sha or sha == expected_sha:
                    return m_path, sha, "transcription_manifest"

    # 3. Exact SHA-256 scan across search_dirs (for Ruxin / renamed files)
    if expected_sha:
        for candidate in all_files:
            if expected_size and candidate.stat().st_size != expected_size:
                continue
            sha = _sha_for_cached(candidate, sha_cache)
            if sha == expected_sha:
                return candidate, sha, "sha256_scan"

    # 4. Fallback to local source.mp4 inside transcript_review/<item> (only if no conflicting legacy_media_filename)
    local_source = review_dir / "source.mp4"
    if local_source.is_file() and (not filename or filename == "source.mp4"):
        sha = _sha_for_cached(local_source, sha_cache)
        if not expected_sha or sha == expected_sha:
            return local_source, sha, "review_source_mp4"

    return None, expected_sha, "unresolved"


def build_manifest(
    *,
    data_root: Path = DEFAULT_DATA_ROOT,
    out_root: Path = DEFAULT_OUT_ROOT,
    search_dirs: tuple[Path, ...] = DEFAULT_MEDIA_SEARCH_DIRS,
    transcription_manifest: Path | None = DEFAULT_TRANSCRIPTION_MANIFEST,
    include_legacy_upgrades: bool = True,
) -> dict[str, Any]:
    """Discover all video sermons needing original-png-markdown.v1 slides."""
    sermons_path = data_root / "config" / "sermon.json"
    sermons = {s["item"]: s for s in read_json(sermons_path)} if sermons_path.is_file() else {}
    series_map, _ = _load_series_order(data_root)
    t_manifest = _load_transcription_manifest(transcription_manifest)
    by_name, all_files = _index_video_files(search_dirs)
    sha_cache: dict[Path, str] = {}

    tr_dir = data_root / "transcript_review"
    items: list[dict[str, Any]] = []
    skipped_current: list[str] = []
    skipped_legacy: list[str] = []
    audio_only_count = 0

    for folder in sorted(p for p in tr_dir.iterdir() if p.is_dir()):
        item = folder.name
        ctx_path = folder / "context.json"
        if not ctx_path.is_file():
            continue
        ctx = read_json(ctx_path)
        src_path = folder / "source-record.json"
        src = read_json(src_path) if src_path.is_file() else {}
        m_entry = t_manifest.get(item, {})

        mime = str(ctx.get("media_mime_type") or "")
        fn = str(src.get("legacy_media_filename") or ctx.get("legacy_media_filename") or "")
        m_media = str(m_entry.get("media_path") or m_entry.get("source_path") or "")
        ext = (Path(fn).suffix or Path(m_media).suffix).lower()
        is_video = mime.startswith("video/") or ext in VIDEO_EXTENSIONS
        if not is_video and (folder / "source.mp4").is_file():
            is_video = has_video_stream(folder / "source.mp4")
        if not is_video:
            audio_only_count += 1
            continue

        slide_state = classify_existing_slides(ctx)
        if slide_state == "current_png_markdown":
            skipped_current.append(item)
            continue
        if slide_state == "legacy_slides" and not include_legacy_upgrades:
            skipped_legacy.append(item)
            continue

        video_path, video_sha, resolved_via = resolve_video_path(
            item=item,
            review_dir=folder,
            context=ctx,
            source_record=src,
            manifest_entry=m_entry,
            by_name=by_name,
            all_files=all_files,
            sha_cache=sha_cache,
        )
        status = str(sermons.get(item, {}).get("status") or "unknown")
        s_idx, i_idx, series_id, series_title = series_map.get(item, (9999, 9999, "unassigned", "(未分系列)"))
        slug = item_slug(item)
        work_dir = out_root / slug / "editor-slides"

        items.append(
            {
                "item": item,
                "slug": slug,
                "status": status,
                "mode": "legacy_upgrade" if slide_state == "legacy_slides" else "fresh",
                "series_id": series_id,
                "series_title": series_title,
                "series_order": [s_idx, i_idx],
                "video_path": str(video_path) if video_path else None,
                "video_sha256": video_sha,
                "video_size": video_path.stat().st_size if video_path and video_path.is_file() else None,
                "resolved_via": resolved_via,
                "context_has_source_video_sha256": bool(ctx.get("source_video_sha256")),
                "work_dir": str(work_dir),
            }
        )

    items.sort(
        key=lambda row: (
            STATUS_PRIORITY.get(row["status"], 99),
            row["series_order"][0],
            row["series_order"][1],
            row["item"],
        )
    )

    manifest = {
        "schema_version": "slide-batch-manifest.v1",
        "created_at": _now_iso(),
        "policy": ORIGINAL_PNG_POLICY,
        "data_root": str(data_root),
        "out_root": str(out_root),
        "audio_only_count": audio_only_count,
        "skipped_current_count": len(skipped_current),
        "skipped_current_items": skipped_current,
        "skipped_legacy_items": skipped_legacy,
        "total_items": len(items),
        "resolved_count": sum(1 for row in items if row["video_path"]),
        "unresolved_count": sum(1 for row in items if not row["video_path"]),
        "items": items,
    }
    save_json(out_root / "batch_manifest.json", manifest)
    return manifest


def prescan_bucket(non_initial_changes: int) -> str:
    if non_initial_changes == 0:
        return "0_changes"
    if non_initial_changes <= 10:
        return "1_10_changes"
    if non_initial_changes <= 40:
        return "11_40_changes"
    if non_initial_changes <= 80:
        return "41_80_changes"
    return "81_plus_changes"


def prescan_item(
    entry: dict[str, Any],
    *,
    camera_deflicker: bool = False,
    work_subdir: str | None = None,
) -> dict[str, Any]:
    """Run local-only ffprobe + sample_and_detect for one manifest item (0 model calls)."""
    item = entry["item"]
    video_str = entry.get("video_path")
    if not video_str or not Path(video_str).is_file():
        return {
            "item": item,
            "status": entry["status"],
            "mode": entry["mode"],
            "prescan_status": "unresolved_video",
            "error": f"Video missing: {video_str}",
        }

    video = Path(video_str)
    work_dir = Path(entry["work_dir"])
    if work_subdir:
        work_dir = work_dir.with_name(work_subdir)
    elif camera_deflicker and work_dir.name == "editor-slides":
        work_dir = work_dir.with_name("editor-slides-deflicker")
    summary_path = work_dir / "prescan-summary.json"
    started = time.perf_counter()

    duration_sec = probe_duration_seconds(video)
    end_ms = math.ceil(duration_sec * 1000)
    kwargs: dict[str, Any] = {"start_ms": 0, "end_ms": end_ms, "include_initial": True}
    if camera_deflicker:
        kwargs["camera_deflicker"] = True
    manifest, candidates = sample_and_detect(video, work_dir / "slides", **kwargs)
    elapsed = round(time.perf_counter() - started, 2)
    cand_list = candidates.get("candidates", [])
    non_initial = sum(1 for c in cand_list if not c.get("initial_acquisition"))
    summary = {
        "schema_version": "slide-prescan-summary.v1",
        "item": item,
        "slug": entry["slug"],
        "status": entry["status"],
        "mode": entry["mode"],
        "series_title": entry["series_title"],
        "video_path": str(video),
        "video_sha256": manifest["identity"]["source_sha256"],
        "original_width": manifest.get("original_width"),
        "original_height": manifest.get("original_height"),
        "duration_sec": round(duration_sec, 2),
        "end_ms": end_ms,
        "candidate_count": len(cand_list),
        "non_initial_changes": non_initial,
        "frames_saved": len(manifest.get("frames", [])),
        "bucket": prescan_bucket(non_initial),
        "prescan_status": "done",
        "elapsed_sec": elapsed,
        "completed_at": _now_iso(),
    }
    save_json(summary_path, summary)
    return summary


def summarize_prescan(results: list[dict[str, Any]]) -> dict[str, Any]:
    done = [r for r in results if r.get("prescan_status") == "done"]
    failed = [r for r in results if r.get("prescan_status") != "done"]
    buckets = Counter(r["bucket"] for r in done)
    by_status = Counter((r["status"], r["bucket"]) for r in done)
    total_duration_hr = round(sum(r["duration_sec"] for r in done) / 3600.0, 2)
    total_candidates = sum(r["candidate_count"] for r in done)
    total_non_initial = sum(r["non_initial_changes"] for r in done)
    # Rough estimate: classify_slides batches 8 candidates per call; extract_originals ~3 calls per 3 unique slides
    # assuming ~55% of non-initial candidates survive as unique teaching slides, plus alignment ~1 call per 18 events.
    est_classify_calls = sum(math.ceil(r["candidate_count"] / 8) for r in done)
    est_unique_slides = sum(
        (0 if r["non_initial_changes"] == 0 else max(1, round(r["non_initial_changes"] * 0.6)))
        for r in done
    )
    est_extract_calls = sum(
        (0 if r["non_initial_changes"] == 0 else 3 * math.ceil(max(1, round(r["non_initial_changes"] * 0.6)) / 3))
        for r in done
    )
    est_align_calls = sum(
        (0 if r["non_initial_changes"] == 0 else math.ceil(max(1, round(r["non_initial_changes"] * 0.6)) / 18))
        for r in done
    )
    return {
        "total": len(results),
        "done": len(done),
        "failed": len(failed),
        "total_duration_hours": total_duration_hr,
        "total_candidates": total_candidates,
        "total_non_initial_changes": total_non_initial,
        "buckets": dict(buckets),
        "by_status_bucket": {f"{s}:{b}": c for (s, b), c in sorted(by_status.items())},
        "estimate": {
            "classify_calls": est_classify_calls,
            "est_unique_slides": est_unique_slides,
            "extract_calls": est_extract_calls,
            "align_calls": est_align_calls,
            "total_codex_calls_approx": est_classify_calls + est_extract_calls + est_align_calls,
        },
        "failed_items": [
            {"item": r["item"], "status": r.get("prescan_status"), "error": r.get("error")}
            for r in failed
        ],
    }


def run_prescan(
    manifest: dict[str, Any],
    *,
    out_root: Path,
    workers: int = 4,
    items_filter: set[str] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    entries = list(manifest["items"])
    if items_filter:
        entries = [e for e in entries if e["item"] in items_filter]
    if limit is not None:
        entries = entries[:limit]

    status_path = out_root / "prescan_status.json"
    lock = threading.Lock()
    results_by_item: dict[str, dict[str, Any]] = {}
    started_at = _now_iso()

    def _flush() -> None:
        ordered = [results_by_item[e["item"]] for e in entries if e["item"] in results_by_item]
        payload = {
            "schema_version": "slide-prescan-status.v1",
            "started_at": started_at,
            "updated_at": _now_iso(),
            "target_count": len(entries),
            "completed_count": len(ordered),
            "summary": summarize_prescan(ordered),
            "items": ordered,
        }
        save_json(status_path, payload)

    def _work(entry: dict[str, Any]) -> dict[str, Any]:
        try:
            return prescan_item(entry)
        except Exception as exc:
            return {
                "item": entry["item"],
                "status": entry["status"],
                "mode": entry["mode"],
                "prescan_status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            }

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        future_map = {pool.submit(_work, entry): entry for entry in entries}
        for future in as_completed(future_map):
            res = future.result()
            with lock:
                results_by_item[res["item"]] = res
                _flush()
                done_n = len(results_by_item)
                print(
                    f"[{done_n}/{len(entries)}] {res['item']} -> {res['prescan_status']} "
                    f"(changes={res.get('non_initial_changes', '-')}, {res.get('elapsed_sec', '-')}s)",
                    flush=True,
                )

    ordered = [results_by_item[e["item"]] for e in entries if e["item"] in results_by_item]
    final_report = {
        "schema_version": "slide-prescan-status.v1",
        "started_at": started_at,
        "updated_at": _now_iso(),
        "target_count": len(entries),
        "completed_count": len(ordered),
        "summary": summarize_prescan(ordered),
        "items": ordered,
    }
    save_json(status_path, final_report)
    return final_report


def is_wave1_item(entry: dict[str, Any], prescan_by_item: dict[str, dict[str, Any]]) -> bool:
    """Wave 1: non-2019 Zoom/HD videos with <=350 prescan changes (fits classify_slides budget)."""
    name = entry["item"]
    if name.startswith("2019") or name.startswith("19"):
        return False
    ps = prescan_by_item.get(name)
    if ps and ps.get("prescan_status") == "done" and ps.get("non_initial_changes", 0) > 350:
        return False
    return True


def is_wave2_2019_item(entry: dict[str, Any]) -> bool:
    """Wave 2: 2019 tripod room-camera recordings."""
    name = entry["item"]
    return name.startswith("2019") or name.startswith("19")


def run_single_full(
    entry: dict[str, Any],
    *,
    data_root: Path,
    apply: bool = False,
    install_scripture_refs: bool = True,
    actor: str = "junyang168@gmail.com",
    camera_deflicker: bool = False,
    work_subdir: str | None = None,
    replace_existing: bool = False,
) -> dict[str, Any]:
    """Run original-png-markdown.v1 slide extraction for one video, handling 0-event videos safely."""
    import copy
    from argparse import Namespace
    from backend.api.sc_api.transcript_review import ReviewError, ReviewStore, digest
    from backend.pipeline import editor_slide_runner
    from backend.pipeline import slide_editor_alignment as alignment
    from backend.pipeline.media_operations import classify_slides
    from backend.pipeline.scripture_slide_references import install as install_scripture_references

    item = entry["item"]
    video = Path(entry["video_path"])
    source_sha = entry["video_sha256"]
    out = Path(entry["work_dir"])
    if work_subdir:
        out = out.with_name(work_subdir)
    elif camera_deflicker and out.name == "editor-slides":
        out = out.with_name("editor-slides-deflicker")
    out.mkdir(parents=True, exist_ok=True)
    receipt_path = out / "batch-run-receipt.json"
    if receipt_path.is_file():
        prior = read_json(receipt_path)
        if prior.get("run_status") in ("applied", "replaced", "no_slides") and (
            not apply or prior.get("run_status") in ("applied", "replaced", "no_slides")
        ):
            return {**prior, "cached_skip": True}

    started = time.perf_counter()
    # Ensure Phase 0 prescan + classify_slides handles 0 teaching-slide videos cleanly
    prescan = prescan_item(entry, camera_deflicker=camera_deflicker, work_subdir=work_subdir)
    if prescan.get("prescan_status") != "done":
        return {"item": item, "run_status": "prescan_failed", "prescan": prescan}

    save_json(out / "master.json", {"source_sha256": source_sha})
    report = classify_slides(out, provider="openai")
    if not report.get("events"):
        receipt = {
            "schema_version": "slide-no-events-receipt.v1",
            "item": item,
            "source_sha256": source_sha,
            "events": 0,
            "selected": 0,
            "run_status": "no_slides",
            "elapsed_sec": round(time.perf_counter() - started, 2),
            "recorded_at": _now_iso(),
        }
        save_json(out / "no-slides-receipt.json", receipt)
        save_json(receipt_path, receipt)
        return receipt

    # When replacing existing slides (e.g. padded-ROI rerun), extract dry-run first then version-replace under lock
    effective_apply = apply and entry.get("mode") != "legacy_upgrade" and not replace_existing
    result = editor_slide_runner.run(
        Namespace(
            root=data_root,
            video=video,
            sha256=source_sha,
            out=out,
            item=item,
            replay=None,
            apply=effective_apply,
            material_policy=ORIGINAL_PNG_POLICY,
        )
    )
    scripture_refs = 0
    scripture_refs_status = "skipped"
    if apply and replace_existing and result.get("selected", 0) > 0:
        store = ReviewStore(data_root.resolve())
        bd_path = out / "editor_slide_bindings.json"
        with store.lock(item):
            rows, ctx = store.load(item)
            revs = ctx.get("reviews") or {}
            if any(str(k).startswith(("g-", "c-")) for k in revs):
                raise ValueError(f"Refusing to replace slides with human reviews for {item}")
            cleaned = copy.deepcopy(ctx)
            cleaned["visual_assets"] = {}
            cleaned["occurrences"] = {}
            cleaned["groups"] = []
            op_id = "replace-slides-padded-" + file_sha(bd_path)[:16]
            store.commit(
                item,
                actor,
                op_id,
                {
                    "version": digest(store.document_value(rows, ctx)),
                    "operations": [{"kind": "replace_slides_padded_roi", "id": "padded"}],
                },
                rows,
                cleaned,
                "replace_slides_padded_roi",
            )
            rows_after, ctx_after = store.load(item)
            new_ver = digest(store.document_value(rows_after, ctx_after))
        alignment.import_bindings_to_review(out, bd_path, store.folder(item), expected_version=new_ver)
        if install_scripture_refs:
            try:
                scripture_refs = install_scripture_references(store, item, out, actor)["references"]
                scripture_refs_status = "installed"
            except ReviewError as exc:
                scripture_refs_status = f"deferred:{exc}"
    elif effective_apply and install_scripture_refs and result.get("selected", 0) > 0:
        store = ReviewStore(data_root.resolve())
        try:
            scripture_refs = install_scripture_references(store, item, out, actor)["references"]
            scripture_refs_status = "installed"
        except ReviewError as exc:
            scripture_refs_status = f"deferred:{exc}"

    run_status = (
        "replaced"
        if (apply and replace_existing and result.get("selected", 0) > 0)
        else (
            "legacy_extracted_pending_refresh"
            if (apply and entry.get("mode") == "legacy_upgrade")
            else ("applied" if effective_apply else "dry_run_done")
        )
    )
    rec = {
        "item": item,
        "status": entry["status"],
        "mode": entry["mode"],
        "run_status": run_status,
        "events": len(report.get("events", [])),
        "selected": result["selected"],
        "scripture_references": scripture_refs,
        "scripture_references_status": scripture_refs_status,
        "report": result["report"],
        "elapsed_sec": round(time.perf_counter() - started, 2),
        "completed_at": _now_iso(),
    }
    save_json(receipt_path, rec)
    return rec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("manifest", "prescan", "run", "backfill-scripture", "upgrade-legacy"), default="prescan")
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--transcription-manifest", type=Path, default=DEFAULT_TRANSCRIPTION_MANIFEST)
    parser.add_argument("--prescan-workers", type=int, default=4)
    parser.add_argument("--codex-workers", type=int, default=2)
    parser.add_argument("--wave", choices=("all", "wave1", "wave2"), default="all")
    parser.add_argument("--camera-deflicker", action="store_true")
    parser.add_argument("--work-subdir", default=None)
    parser.add_argument("--replace-existing", action="store_true")
    parser.add_argument("--items", nargs="*", help="Optional explicit item names to filter")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--skip-legacy-upgrades", action="store_true")
    parser.add_argument("--rebuild-manifest", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-scripture-refs", action="store_true")
    parser.add_argument("--actor", default="junyang168@gmail.com")
    args = parser.parse_args(argv)

    manifest_path = args.out_root / "batch_manifest.json"
    if args.phase == "manifest" or args.rebuild_manifest or not manifest_path.is_file():
        manifest = build_manifest(
            data_root=args.data_root,
            out_root=args.out_root,
            transcription_manifest=args.transcription_manifest,
            include_legacy_upgrades=not args.skip_legacy_upgrades,
        )
    else:
        manifest = read_json(manifest_path)
    print(
        f"Manifest ready: {manifest['total_items']} videos "
        f"(resolved={manifest['resolved_count']}, unresolved={manifest['unresolved_count']}, "
        f"skipped_current={manifest['skipped_current_count']}, audio_only={manifest['audio_only_count']})",
        flush=True,
    )
    if args.phase == "manifest":
        return 0

    items_filter = set(args.items) if args.items else None
    if args.phase == "prescan":
        report = run_prescan(
            manifest,
            out_root=args.out_root,
            workers=args.prescan_workers,
            items_filter=items_filter,
            limit=args.limit,
        )
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)
        return 0

    if args.phase == "upgrade-legacy":
        import copy
        from backend.api.sc_api.transcript_review import ReviewStore, digest
        from backend.pipeline import slide_editor_alignment as alignment
        from backend.pipeline.scripture_slide_references import install as install_scripture_references

        store = ReviewStore(args.data_root.resolve())
        entries = [e for e in manifest["items"] if e.get("mode") == "legacy_upgrade"]
        if items_filter:
            entries = [e for e in entries if e["item"] in items_filter]
        upgraded = []
        for entry in entries:
            item = entry["item"]
            out = Path(entry["work_dir"])
            ev_path = out / "slide_evidence.json"
            bd_path = out / "editor_slide_bindings.json"
            if not (ev_path.is_file() and bd_path.is_file()):
                upgraded.append({"item": item, "status": "missing_extracted_artifacts"})
                continue
            with store.lock(item):
                rows, ctx = store.load(item)
                if classify_existing_slides(ctx) == "current_png_markdown":
                    upgraded.append({"item": item, "status": "already_current", "visual_assets": len(ctx.get("visual_assets", {}))})
                    continue
                if any(
                    isinstance(v, dict) and (v.get("source_material") or v.get("manual_resolution"))
                    for v in (ctx.get("visual_assets") or {}).values()
                ):
                    raise ValueError(f"Refusing to clear non-legacy visual assets for {item}")
                revs = ctx.get("reviews") or {}
                if any(str(k).startswith(("g-", "c-")) for k in revs):
                    raise ValueError(f"Refusing to clear human slide reviews for {item}")
                cleaned = copy.deepcopy(ctx)
                cleaned["visual_assets"] = {}
                cleaned["occurrences"] = {}
                cleaned["groups"] = []
                op_id = "clear-legacy-slides-" + file_sha(bd_path)[:16]
                store.commit(
                    item,
                    args.actor,
                    op_id,
                    {
                        "version": digest(store.document_value(rows, ctx)),
                        "operations": [{"kind": "clear_legacy_slides_for_upgrade", "id": "legacy"}],
                    },
                    rows,
                    cleaned,
                    "clear_legacy_slides_for_upgrade",
                )
                rows_after, ctx_after = store.load(item)
                new_ver = digest(store.document_value(rows_after, ctx_after))
            imp = alignment.import_bindings_to_review(
                out, bd_path, store.folder(item), expected_version=new_ver
            )
            sr = install_scripture_references(store, item, out, args.actor)["references"]
            receipt_path = out / "batch-run-receipt.json"
            if receipt_path.is_file():
                rec = read_json(receipt_path)
                rec["run_status"] = "applied"
                rec["scripture_references"] = sr
                rec["scripture_references_status"] = "installed"
                save_json(receipt_path, rec)
            upgraded.append(
                {
                    "item": item,
                    "status": "upgraded",
                    "visual_assets": imp["visual_assets"],
                    "occurrences": imp["occurrences"],
                    "scripture_references": sr,
                }
            )
        print(json.dumps({"upgraded": upgraded}, ensure_ascii=False, indent=2), flush=True)
        return 0

    if args.phase == "backfill-scripture":
        from backend.api.sc_api.transcript_review import ReviewStore
        from backend.pipeline.scripture_slide_references import install as install_scripture_references

        store = ReviewStore(args.data_root.resolve())
        entries = list(manifest["items"])
        if items_filter:
            entries = [e for e in entries if e["item"] in items_filter]
        installed_items = []
        total_refs = 0
        for entry in entries:
            out = Path(entry["work_dir"])
            if not (out / "report.json").is_file():
                continue
            res = install_scripture_references(store, entry["item"], out, args.actor)
            refs = res["references"]
            total_refs += refs
            installed_items.append({"item": entry["item"], "references": refs})
            receipt_path = out / "batch-run-receipt.json"
            if receipt_path.is_file():
                rec = read_json(receipt_path)
                rec["scripture_references"] = refs
                rec["scripture_references_status"] = "installed"
                save_json(receipt_path, rec)
        print(
            json.dumps(
                {"items_checked": len(installed_items), "total_references": total_refs, "items": installed_items},
                ensure_ascii=False,
                indent=2,
            ),
            flush=True,
        )
        return 0

    # --phase run: strict bounded Codex subscription pool (max 2)
    if args.codex_workers > 2:
        raise ValueError("Codex subscription concurrency must not exceed 2")
    prescan_status_path = args.out_root / "prescan_status.json"
    prescan_by_item = (
        {r["item"]: r for r in read_json(prescan_status_path).get("items", [])}
        if prescan_status_path.is_file()
        else {}
    )
    entries = list(manifest["items"])
    if args.wave == "wave1":
        entries = [e for e in entries if is_wave1_item(e, prescan_by_item)]
    elif args.wave == "wave2":
        entries = [e for e in entries if is_wave2_2019_item(e)]
    if items_filter:
        entries = [e for e in entries if e["item"] in items_filter]
    if args.limit is not None:
        entries = entries[: args.limit]

    run_status_path = args.out_root / (
        "wave2_padded_run_status.json"
        if args.replace_existing
        else ("wave2_run_status.json" if args.wave == "wave2" else "batch_run_status.json")
    )
    lock = threading.Lock()
    results_by_item: dict[str, dict[str, Any]] = {}
    started_at = _now_iso()

    def _flush_run() -> None:
        ordered = [results_by_item[e["item"]] for e in entries if e["item"] in results_by_item]
        counts = Counter(r.get("run_status", "unknown") for r in ordered)
        save_json(
            run_status_path,
            {
                "schema_version": "slide-batch-run-status.v1",
                "started_at": started_at,
                "updated_at": _now_iso(),
                "wave": args.wave,
                "apply": args.apply,
                "target_count": len(entries),
                "completed_count": len(ordered),
                "status_counts": dict(counts),
                "items": ordered,
            },
        )

    def _safe_run(entry: dict[str, Any]) -> dict[str, Any]:
        try:
            return run_single_full(
                entry,
                data_root=args.data_root,
                apply=args.apply,
                install_scripture_refs=not args.no_scripture_refs,
                actor=args.actor,
                camera_deflicker=args.camera_deflicker or args.wave == "wave2",
                work_subdir=args.work_subdir,
                replace_existing=args.replace_existing,
            )
        except Exception as exc:
            return {
                "item": entry["item"],
                "status": entry["status"],
                "mode": entry["mode"],
                "run_status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "completed_at": _now_iso(),
            }

    with ThreadPoolExecutor(max_workers=max(1, args.codex_workers)) as pool:
        futs = [pool.submit(_safe_run, entry) for entry in entries]
        for fut in as_completed(futs):
            res = fut.result()
            with lock:
                results_by_item[res["item"]] = res
                _flush_run()
                done_n = len(results_by_item)
                print(
                    f"[{done_n}/{len(entries)}] {res['item']} -> {res['run_status']} "
                    f"(selected={res.get('selected', '-')}, scripture={res.get('scripture_references', '-')}, "
                    f"{res.get('elapsed_sec', '-')}s)",
                    flush=True,
                )

    ordered = [results_by_item[e["item"]] for e in entries if e["item"] in results_by_item]
    print(json.dumps({"completed": len(ordered), "counts": dict(Counter(r.get("run_status") for r in ordered))}, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
