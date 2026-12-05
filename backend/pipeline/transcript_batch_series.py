"""Series-ordered four-pool batch scheduler for non-published sermon transcription."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

from backend.pipeline import transcript_gemini_proofreading as flow
from backend.pipeline.slide_change_pilot import file_sha, object_sha, read_json, save_json

DEFAULT_DATA_ROOT = Path("/opt/homebrew/var/www/church/web/data")
DEFAULT_OUT_ROOT = Path("/Volumes/Jun SSD/sermon-media-batches/eval-v1-batch")
DEFAULT_ALIGNER = Path("/Users/junyang/app/smart-answer/.venv-align/bin/python")
DEFAULT_CODEX_FALLBACK = Path(
    "/Volumes/Jun SSD/wang-knowledge-platform-staging/exegesis-grouping-411/"
    "subscription-cli-0.160.0/node_modules/@openai/codex-darwin-arm64/vendor/"
    "aarch64-apple-darwin/bin/codex"
)
DEFAULT_MEDIA_SEARCH_DIRS = (
    Path("/Volumes/Jun SSD/church-website-video"),
    Path("/Volumes/Jun SSD/Ruxin Share"),
    Path("/Volumes/Jun SSD/Ruixin"),
    Path("/Volumes/Jun SSD/HLC"),
    Path("/Volumes/Jun SSD/2019 年"),
)
MEDIA_EXTENSIONS = (".mp4", ".mp3", ".wav", ".flac", ".aac", ".m4a", ".mov")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def item_slug(item: str) -> str:
    """Return a stable, filesystem-safe directory name for a sermon item."""
    safe = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", item).strip("._") or "sermon"
    digest = hashlib.sha256(item.encode("utf-8")).hexdigest()[:8]
    return f"{safe[:64]}-{digest}"


def _has_human_edits(data_root: Path, item: str) -> bool:
    tr_dir = data_root / "transcript_review" / item
    ctx_path = tr_dir / "context.json"
    if ctx_path.is_file():
        try:
            if int(read_json(ctx_path).get("revision", 1)) > 1:
                return True
        except Exception:
            pass
    rev_dir = tr_dir / "revisions"
    if rev_dir.is_dir():
        return len(list(rev_dir.glob("*.json"))) > 1
    return False


def _index_media_dirs(search_dirs: tuple[Path, ...]) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS:
                index.setdefault(path.name, path)
    return index


def _load_ingest_recordings() -> dict[str, Path]:
    if not any(os.environ.get(k) for k in ("MEDIA_BATCH_DATABASE_URL", "KNOWLEDGE_DATABASE_URL", "DATABASE_URL")):
        return {}
    try:
        from backend.pipeline.media_batch.store import Store

        store = Store()
        with store.connection() as conn:
            rows = conn.execute("SELECT item, info FROM media_ingest.recordings").fetchall()
        return {
            row["item"]: Path(row["info"]["source"])
            for row in rows
            if row.get("info") and row["info"].get("source")
        }
    except Exception:
        return {}


def materialize_source_group(group_json: Path, assembled_dir: Path) -> Path | None:
    """Assemble multi-part camera .MTS recordings into a single deterministic 16kHz mono .flac."""
    spec = read_json(group_json)
    parts = spec.get("parts") or []
    if not parts:
        return None
    group_name = spec.get("group") or group_json.stem
    target = assembled_dir / f"{group_name}.flac"
    receipt = assembled_dir / f"{group_name}.receipt.json"
    if target.is_file() and receipt.is_file():
        saved = read_json(receipt)
        if saved.get("parts") == parts and file_sha(target) == saved.get("sha256"):
            return target
    for part in parts:
        p = Path(part["path"])
        if "|" in str(p) or not p.is_file() or file_sha(p) != part["sha256"]:
            return None
    assembled_dir.mkdir(parents=True, exist_ok=True)
    temp = assembled_dir / f".{group_name}.assembling.flac"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-i", "concat:" + "|".join(p["path"] for p in parts),
            "-map", "0:a:0", "-ac", "1", "-ar", "16000", str(temp),
        ],
        check=True,
    )
    os.replace(temp, target)
    save_json(receipt, {"group": group_name, "parts": parts, "sha256": file_sha(target)})
    return target


def resolve_sermon_media(
    data_root: Path,
    item: str,
    media_index: dict[str, Path],
    ingest_map: dict[str, Path],
    *,
    assembled_dir: Path | None = None,
) -> Path | None:
    """Locate the local media file for a sermon without touching production files."""
    tr_dir = data_root / "transcript_review" / item
    for ext in MEDIA_EXTENSIONS:
        candidate = tr_dir / f"source{ext}"
        if candidate.is_file():
            return candidate
    if item in ingest_map and ingest_map[item].is_file():
        src = ingest_map[item]
        if src.suffix.lower() in MEDIA_EXTENSIONS:
            return src
        if src.suffix.lower() == ".json" and assembled_dir is not None:
            return materialize_source_group(src, assembled_dir)
    rec_path = tr_dir / "source-record.json"
    if rec_path.is_file():
        rec = read_json(rec_path)
        for key in ("source", "media_path", "path"):
            val = rec.get(key)
            if val and Path(val).is_file():
                return Path(val)
        lfn = rec.get("legacy_media_filename")
        if lfn and lfn in media_index:
            return media_index[lfn]
    for ext in MEDIA_EXTENSIONS:
        if f"{item}{ext}" in media_index:
            return media_index[f"{item}{ext}"]
    return None


def _is_already_published_or_preview(data_root: Path, row: dict) -> bool:
    item = row.get("item", "")
    if row.get("status") == "published":
        return True
    if "預覽" in item or "预览" in item:
        return True
    return (data_root / "script_published" / f"{item}.json").is_file()


def build_series_queue(
    data_root: Path,
    *,
    statuses: set[str] | None = None,
    series_filter: set[str] | None = None,
    exclude_series: set[str] | None = None,
    include_ungrouped: bool = True,
    media_search_dirs: tuple[Path, ...] = DEFAULT_MEDIA_SEARCH_DIRS,
    ingest_map: dict[str, Path] | None = None,
    assembled_dir: Path | None = None,
) -> list[dict]:
    """Build a series-ordered queue of non-published sermons with protection metadata."""
    sermons = read_json(data_root / "config" / "sermon.json")
    series_list = read_json(data_root / "config" / "sermon_series.json")
    by_item = {row["item"]: row for row in sermons if not _is_already_published_or_preview(data_root, row)}

    media_index = _index_media_dirs(media_search_dirs)
    resolved_ingest = _load_ingest_recordings() if ingest_map is None else ingest_map

    seen: set[str] = set()
    ordered: list[tuple[str, str, int, dict]] = []
    for sr in series_list:
        sid = sr.get("id", "")
        stitle = sr.get("title", "")
        if exclude_series and (sid in exclude_series or stitle in exclude_series):
            seen.update(sr.get("sermons", []))
            continue
        if series_filter and sid not in series_filter and stitle not in series_filter:
            seen.update(sr.get("sermons", []))
            continue
        for pos, item in enumerate(sr.get("sermons", [])):
            if item in seen or item not in by_item:
                continue
            seen.add(item)
            ordered.append((sid, stitle, pos, by_item[item]))

    if include_ungrouped and not series_filter:
        for pos, row in enumerate(sermons):
            item = row["item"]
            if item in seen or item not in by_item:
                continue
            seen.add(item)
            ordered.append(("__ungrouped__", "未歸入系列", pos, row))

    queue: list[dict] = []
    for sid, stitle, pos, row in ordered:
        status = row.get("status", "")
        if statuses and status not in statuses:
            continue
        item = row["item"]
        media_path = resolve_sermon_media(data_root, item, media_index, resolved_ingest, assembled_dir=assembled_dir)
        queue.append({
            "item": item,
            "slug": item_slug(item),
            "title": row.get("title") or item,
            "status": status,
            "series_id": sid,
            "series_title": stitle,
            "series_position": pos,
            "has_human_edits": _has_human_edits(data_root, item),
            "media_path": str(media_path) if media_path else None,
        })
    return queue


def _ensure_codex_env() -> None:
    if not os.environ.get("CODEX_EXECUTABLE") and not shutil.which("codex"):
        if DEFAULT_CODEX_FALLBACK.is_file():
            os.environ["CODEX_EXECUTABLE"] = str(DEFAULT_CODEX_FALLBACK)


def import_candidate_to_editor(data_root: Path, item: str, out_dir: Path) -> dict:
    """Safely import a completed layout.json into the Editor for unedited non-published sermons."""
    from backend.api.sc_api.transcript_review import ReviewStore, atomic, file_hash, read

    layout_path = out_dir / "layout.json"
    saved = read_json(layout_path)
    if saved.get("output_sha256") != object_sha(saved.get("value")):
        raise ValueError(f"Invalid layout checksum in {layout_path}")
    paragraphs = saved["value"]["paragraphs"]
    if not paragraphs:
        raise ValueError(f"Empty paragraphs in {layout_path}")

    store = ReviewStore(data_root)
    with store.lock(item):
        _, meta = store.meta(item)
        if _is_already_published_or_preview(data_root, meta):
            return {"imported": False, "reason": "published_protected"}
        if _has_human_edits(data_root, item):
            return {"imported": False, "reason": "human_edits_protected"}

        tr_dir = store.folder(item)
        ctx_path = tr_dir / "context.json"
        ctx = read(ctx_path, {}) if ctx_path.is_file() else {}
        if ctx.get("reviews"):
            return {"imported": False, "reason": "human_reviews_protected"}

        script_path = data_root / "script_review" / f"{item}.json"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_dir = tr_dir / "backups" / f"pre-batch-{stamp}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        if script_path.is_file():
            shutil.copy2(script_path, backup_dir / f"{item}.script_review.json")
        if ctx_path.is_file():
            shutil.copy2(ctx_path, backup_dir / "context.json")

        rows = [
            {"index": str(p["index"]), "text": p["text"], "type": "content"}
            for p in paragraphs
        ]
        atomic(script_path, rows)

        bindings = {
            str(p["index"]): {
                "source_paragraph_id": str(p["index"]),
                "start_ms": round(p["start"] * 1000),
                "end_ms": round(p["end"] * 1000),
            }
            for p in paragraphs
        }
        updated_ctx = {
            "schema_version": ctx.get("schema_version", 1),
            **ctx,
            "revision": 1,
            "script_sha256": file_hash(script_path),
            "paragraph_bindings": bindings,
            "groups": ctx.get("groups", []),
            "reviews": {},
            "occurrences": ctx.get("occurrences", {}),
            "gemini_candidate_import": {
                "layout_sha256": file_sha(layout_path),
                "imported_at": _now_iso(),
            },
        }
        atomic(ctx_path, updated_ctx)
        rev1 = tr_dir / "revisions" / "00000001.json"
        if rev1.is_file() or not list((tr_dir / "revisions").glob("*.json")):
            atomic(rev1, {"script": rows, "context": updated_ctx})

    actor = meta.get("assigned_to") or "junyang168@gmail.com"
    try:
        store.document(actor, item)
    except Exception:
        store.document("junyang168@gmail.com", item)

    receipt = {
        "imported": True,
        "item": item,
        "paragraphs": len(rows),
        "layout_sha256": file_sha(layout_path),
        "imported_at": _now_iso(),
    }
    save_json(out_dir / "editor_import.json", receipt)
    return receipt


def _is_billing_exhausted(exc: Exception) -> bool:
    msg = f"{type(exc).__name__}: {exc}"
    return "402" in msg and ("RESOURCE_EXHAUSTED" in msg or "Payment Required" in msg or "prepayment" in msg)


def _run_sermon_through_pools(
    entry: dict,
    out_dir: Path,
    aligner: Path | None,
    agy_model: str,
    asr_pool: ThreadPoolExecutor,
    agy_pool: ThreadPoolExecutor,
    codex_pool: ThreadPoolExecutor,
    mps_lock: threading.Lock,
    status_callback,
    *,
    skip_completed: bool = True,
    data_root: Path | None = None,
    auto_import: bool = False,
    billing_exhausted: threading.Event | None = None,
) -> dict:
    """Advance one sermon sequentially across the four resource pools."""
    media = Path(entry["media_path"])
    started = time.monotonic()
    common = {
        "aligner": aligner,
        "refine_mode": "patch",
        "flash_transport": "agy",
        "agy_model": agy_model,
        "sol_transport": "codex",
        "audio_repetitions": False,
    }

    def run_stage(pool: ThreadPoolExecutor, through: str, *, use_mps: bool = False):
        status_callback(entry["item"], "running", stage=through)

        def _task():
            if use_mps:
                with mps_lock:
                    return flow.run(None, media, out_dir, through=through, **common)
            return flow.run(None, media, out_dir, through=through, **common)

        return pool.submit(_task).result()

    if skip_completed and (out_dir / "layout.json").is_file():
        import_result = None
        if auto_import and data_root is not None and not (out_dir / "editor_import.json").is_file():
            import_result = import_candidate_to_editor(data_root, entry["item"], out_dir)
        status_callback(entry["item"], "skipped_completed", stage="layout", elapsed_s=0.0, editor_import=import_result)
        return {"item": entry["item"], "status": "skipped_completed", "editor_import": import_result}

    try:
        if billing_exhausted is not None and billing_exhausted.is_set() and not (out_dir / "transcribe.json").is_file():
            status_callback(entry["item"], "paused_billing", stage="transcribe", error="Paused after HTTP 402")
            return {"item": entry["item"], "status": "paused_billing"}
        run_stage(asr_pool, "transcribe")
        run_stage(agy_pool, "flash")
        run_stage(codex_pool, "timing", use_mps=True)
        run_stage(agy_pool, "speakers")
        run_stage(codex_pool, "layout")
        import_result = None
        if auto_import and data_root is not None:
            status_callback(entry["item"], "running", stage="editor_import")
            import_result = import_candidate_to_editor(data_root, entry["item"], out_dir)
        elapsed = round(time.monotonic() - started, 2)
        status_callback(entry["item"], "completed", stage="layout", elapsed_s=elapsed, editor_import=import_result)
        return {"item": entry["item"], "status": "completed", "elapsed_s": elapsed, "editor_import": import_result}
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        if billing_exhausted is not None and _is_billing_exhausted(exc):
            billing_exhausted.set()
        elif "429" in msg or "Too Many Requests" in msg:
            time.sleep(30)
        elapsed = round(time.monotonic() - started, 2)
        status_callback(entry["item"], "failed", error=msg, elapsed_s=elapsed)
        return {"item": entry["item"], "status": "failed", "error": str(exc), "elapsed_s": elapsed}


def run_series_batch(
    queue: list[dict],
    out_root: Path,
    *,
    aligner: Path | None = None,
    agy_model: str = "gemini-4-hydrogen-low",
    asr_workers: int = 1,
    agy_workers: int = 3,
    codex_workers: int = 2,
    skip_completed: bool = True,
    data_root: Path | None = None,
    auto_import: bool = False,
) -> dict:
    """Execute the four-pool batch pipeline for all ready sermons in series order."""
    if codex_workers > 2:
        raise ValueError("Codex subscription pool must not exceed 2 concurrent workers")
    _ensure_codex_env()
    out_root.mkdir(parents=True, exist_ok=True)
    save_json(out_root / "batch_manifest.json", {"generated_at": _now_iso(), "count": len(queue), "items": queue})

    status_lock = threading.Lock()
    status_path = out_root / "batch_status.json"
    statuses: dict[str, dict] = {}
    for entry in queue:
        statuses[entry["item"]] = {
            "item": entry["item"],
            "series_id": entry["series_id"],
            "series_title": entry["series_title"],
            "has_human_edits": entry["has_human_edits"],
            "media_ready": bool(entry["media_path"]),
            "status": "pending" if entry["media_path"] else "missing_media",
        }

    def update_status(item: str, state: str, **fields) -> None:
        with status_lock:
            statuses[item].update({"status": state, "updated_at": _now_iso(), **fields})
            save_json(status_path, {"updated_at": _now_iso(), "items": list(statuses.values())})

    ready = []
    for entry in queue:
        if not entry["media_path"]:
            continue
        out_dir = out_root / entry["slug"]
        already_done = skip_completed and (out_dir / "layout.json").is_file()
        needs_import = auto_import and data_root is not None and not (out_dir / "editor_import.json").is_file()
        if already_done and not needs_import:
            statuses[entry["item"]]["status"] = "skipped_completed"
        else:
            ready.append(entry)
    save_json(status_path, {"updated_at": _now_iso(), "items": list(statuses.values())})

    mps_lock = threading.Lock()
    billing_exhausted = threading.Event()
    driver_workers = max(1, asr_workers + agy_workers + codex_workers)
    with (
        ThreadPoolExecutor(max_workers=max(1, asr_workers)) as asr_pool,
        ThreadPoolExecutor(max_workers=max(1, agy_workers)) as agy_pool,
        ThreadPoolExecutor(max_workers=max(1, codex_workers)) as codex_pool,
        ThreadPoolExecutor(max_workers=driver_workers) as driver_pool,
    ):
        futures = [
            driver_pool.submit(
                _run_sermon_through_pools,
                entry,
                out_root / entry["slug"],
                aligner,
                agy_model,
                asr_pool,
                agy_pool,
                codex_pool,
                mps_lock,
                update_status,
                skip_completed=skip_completed,
                data_root=data_root,
                auto_import=auto_import,
                billing_exhausted=billing_exhausted,
            )
            for entry in ready
        ]
        results = [f.result() for f in futures]

    summary = {
        "total": len(queue),
        "ready_submitted": len(ready),
        "completed": sum(1 for r in results if r["status"] == "completed"),
        "skipped_completed": sum(1 for r in results if r["status"] == "skipped_completed"),
        "imported": sum(1 for r in results if (r.get("editor_import") or {}).get("imported")),
        "failed": sum(1 for r in results if r["status"] == "failed"),
        "missing_media": sum(1 for e in queue if not e["media_path"]),
    }
    return summary


def main() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(".env")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Series-ordered 4-pool batch transcription scheduler")
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--aligner", type=Path, default=DEFAULT_ALIGNER if DEFAULT_ALIGNER.is_file() else None)
    parser.add_argument("--agy-model", default="gemini-4-hydrogen-low")
    parser.add_argument("--status", action="append", dest="statuses", help="Filter sermon status (ready, assigned, processing)")
    parser.add_argument("--series", action="append", dest="series_filter", help="Filter series id or title")
    parser.add_argument("--exclude-series", action="append", dest="exclude_series", help="Exclude series id or title")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--asr-workers", type=int, default=1)
    parser.add_argument("--agy-workers", type=int, default=3)
    parser.add_argument("--codex-workers", type=int, default=2)
    parser.add_argument("--no-skip-completed", action="store_true")
    parser.add_argument("--no-auto-import", action="store_true", help="Do not auto-import completed unedited drafts into Editor")
    parser.add_argument("--dry-run", action="store_true", help="Print series plan and write batch_manifest.json without running models")
    args = parser.parse_args()

    queue = build_series_queue(
        args.data_root,
        statuses=set(args.statuses) if args.statuses else None,
        series_filter=set(args.series_filter) if args.series_filter else None,
        exclude_series=set(args.exclude_series) if args.exclude_series else None,
        assembled_dir=args.out_root / "mts-assembled",
    )
    if args.limit is not None:
        queue = queue[: args.limit]

    if args.dry_run:
        args.out_root.mkdir(parents=True, exist_ok=True)
        save_json(args.out_root / "batch_manifest.json", {"generated_at": _now_iso(), "count": len(queue), "items": queue})
        print(json.dumps({
            "total": len(queue),
            "media_ready": sum(1 for e in queue if e["media_path"]),
            "missing_media": sum(1 for e in queue if not e["media_path"]),
            "human_edited_protected": sum(1 for e in queue if e["has_human_edits"]),
            "series_count": len({e["series_id"] for e in queue}),
        }, ensure_ascii=False, indent=2))
        return

    summary = run_series_batch(
        queue,
        args.out_root,
        aligner=args.aligner,
        agy_model=args.agy_model,
        asr_workers=args.asr_workers,
        agy_workers=args.agy_workers,
        codex_workers=args.codex_workers,
        skip_completed=not args.no_skip_completed,
        data_root=args.data_root,
        auto_import=not args.no_auto_import,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
