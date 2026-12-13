"""Checkpointed multi-series batch runner for sermon argument-layer scaling (#986).

Fail-closed gates enforced before any model call:
  1. ``argument_excluded: true`` series are always skipped.
  2. Series already loaded in PostgreSQL (``wang_knowledge.change_sets``) are skipped unless ``--force``.
  3. Any series containing video sermons without ``slides_ready: true`` is blocked (``blocked_video_slides``).
  4. Ruxin audio series are skipped by default (``--include-ruxin`` or ``--only-ruxin`` to enable after smoke test).
  5. Standalone topical / Q&A / baptism groups default to ``independent_lectures=True`` unless overridden.
  6. Durable ``batch_state.json`` is atomically updated after every series for safe resume.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional

from backend.pipeline import series_unit_pipeline as sup
from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write

INDEPENDENT_LECTURE_GROUPS: frozenset[str] = frozenset({"問答與雜題", "洗禮與見證"})


def _preset_slug_by_catalog_id() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for slug, info in sup.SERIES_PRESETS.items():
        for key in ("prefix", "title"):
            val = (info.get(key) or "").strip("\u200b ")
            if val:
                mapping[val] = slug
    return mapping


def _load_sermon_index(data_base_dir: Path) -> dict[str, dict[str, Any]]:
    sermon_path = data_base_dir / "config" / "sermon.json"
    if not sermon_path.exists():
        return {}
    raw = json.loads(sermon_path.read_text(encoding="utf-8"))
    rows = raw if isinstance(raw, list) else list(raw.values())
    return {str(r.get("item") or "").strip(): r for r in rows if r.get("item")}


def query_loaded_series_ids(data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR) -> set[str]:
    """Return fully loaded series IDs from PostgreSQL (``wang_knowledge.change_sets``).

    Fail-closed end-to-end check: when ``segmentation.json`` exists for a series,
    require every expected ``unit_id`` to have an active applied/approved/draft
    change set before treating the series as already loaded.
    """
    from dotenv import load_dotenv
    from backend.pipeline import argument_review

    load_dotenv(".env")
    loaded_units_by_series: dict[str, set[str]] = {}
    with argument_review.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT metadata->>'series_id', metadata->>'unit_id'
                FROM wang_knowledge.change_sets
                WHERE status IN ('applied', 'approved', 'draft')
                  AND metadata->>'series_id' IS NOT NULL
                """
            )
            for row in cur.fetchall():
                if not row or not row[0]:
                    continue
                sid = str(row[0]).strip("\u200b ")
                uid = str(row[1]).strip() if row[1] else ""
                loaded_units_by_series.setdefault(sid, set())
                if uid:
                    loaded_units_by_series[sid].add(uid)

    series_root = Path(data_base_dir) / "unit_argument_series"
    fully_loaded: set[str] = set()
    for sid, loaded_uids in loaded_units_by_series.items():
        seg_path = series_root / sid / "segmentation.json"
        if seg_path.exists():
            try:
                seg = json.loads(seg_path.read_text(encoding="utf-8"))
                expected_uids = {
                    str(u.get("unit_id") or "").strip()
                    for u in (seg.get("units") or [])
                    if u.get("unit_id")
                }
                if expected_uids and not expected_uids.issubset(loaded_uids):
                    continue
            except Exception:  # noqa: BLE001
                continue
        fully_loaded.add(sid)
    return fully_loaded


def _classify_sermon_media(item: str, sermon_index: dict[str, dict[str, Any]]) -> str:
    row = sermon_index.get(item.strip())
    if row is None:
        if "mp4" in item.lower():
            return "video"
        return "unknown"
    mtype = row.get("type")
    if mtype == "audio":
        return "audio"
    if mtype == "video" or "mp4" in item.lower():
        return "video"
    return "unknown"


def classify_catalog_series(
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
    *,
    loaded_series_ids: Optional[set[str]] = None,
    include_ruxin: bool = False,
    only_ruxin: bool = False,
    groups: Optional[list[str]] = None,
    series_filter: Optional[list[str]] = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Deterministically classify every series in ``sermon_series.json`` for batch execution."""
    catalog_path = Path(data_base_dir) / "config" / "sermon_series.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    sermon_index = _load_sermon_index(Path(data_base_dir))
    slug_map = _preset_slug_by_catalog_id()
    loaded = {s.strip("\u200b ") for s in (loaded_series_ids or set())}
    group_set = set(groups) if groups else None
    filter_set = {s.strip("\u200b ") for s in series_filter} if series_filter else None

    records: list[dict[str, Any]] = []
    for entry in catalog:
        catalog_id = str(entry.get("id") or "").strip("\u200b ")
        series_key = slug_map.get(catalog_id, catalog_id)
        group = str(entry.get("group") or "")
        sermons = list(entry.get("sermons") or [])

        if group_set is not None and group not in group_set:
            continue
        if filter_set is not None and catalog_id not in filter_set and series_key not in filter_set:
            continue

        audio_items: list[str] = []
        video_items: list[str] = []
        unknown_items: list[str] = []
        for s in sermons:
            kind = _classify_sermon_media(s, sermon_index)
            if kind == "audio":
                audio_items.append(s)
            elif kind == "video":
                video_items.append(s)
            else:
                unknown_items.append(s)

        is_ruxin = "ruxin" in catalog_id.lower() or any("ruxin" in s.lower() for s in sermons)
        slides_ready = bool(entry.get("slides_ready"))
        if "independent_lectures" in entry:
            indep = bool(entry["independent_lectures"])
        else:
            indep = group in INDEPENDENT_LECTURE_GROUPS

        if entry.get("argument_excluded"):
            readiness = "excluded"
            reason = str(entry.get("argument_excluded_reason") or "argument_excluded=true")
        elif not force and (series_key in loaded or catalog_id in loaded):
            readiness = "already_loaded"
            reason = "already loaded in PostgreSQL"
        elif video_items and not slides_ready:
            readiness = "blocked_video_slides"
            reason = f"{len(video_items)} video sermon(s) waiting for slides_ready=true"
        elif unknown_items and not slides_ready:
            readiness = "blocked_unknown_media"
            reason = f"{len(unknown_items)} sermon(s) with unclassified media type"
        elif only_ruxin and not is_ruxin:
            readiness = "filtered_non_ruxin"
            reason = "skipped by --only-ruxin"
        elif is_ruxin and not (include_ruxin or only_ruxin):
            readiness = "skipped_ruxin"
            reason = "Ruxin audio awaits smoke test (pass --include-ruxin to run)"
        elif not sermons:
            readiness = "empty"
            reason = "no sermons in series"
        else:
            readiness = "ready_video_with_slides" if video_items else "ready_audio"
            reason = "ready"

        records.append(
            {
                "series_key": series_key,
                "catalog_id": catalog_id,
                "title": str(entry.get("title") or catalog_id),
                "group": group,
                "sermon_count": len(sermons),
                "audio_count": len(audio_items),
                "video_count": len(video_items),
                "unknown_media_count": len(unknown_items),
                "is_ruxin": is_ruxin,
                "slides_ready": slides_ready,
                "independent_lectures": indep,
                "readiness": readiness,
                "reason": reason,
            }
        )
    return records


def _load_batch_state(state_path: Path) -> dict[str, Any]:
    if state_path.exists():
        return json.loads(state_path.read_text(encoding="utf-8"))
    return {"version": "series_batch_state_v1", "series": {}}


def _save_batch_state(state_path: Path, state: dict[str, Any]) -> None:
    _atomic_artifact_write(
        state_path,
        json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"),
    )


def run_series_batch(
    *,
    data_base_dir: Path = sup.DEFAULT_DATA_BASE_DIR,
    state_path: Optional[Path] = None,
    phase: str = "all",
    groups: Optional[list[str]] = None,
    series_filter: Optional[list[str]] = None,
    include_ruxin: bool = False,
    only_ruxin: bool = False,
    max_series: Optional[int] = None,
    workers: int = 2,
    review_model: str = sup.DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = True,
    auto_load: bool = True,
    dry_run: bool = False,
    force: bool = False,
    stop_on_error: bool = False,
    loaded_series_ids: Optional[set[str]] = None,
    phase_a_fn: Optional[Callable[..., dict[str, Any]]] = None,
    phase_b_fn: Optional[Callable[..., dict[str, Any]]] = None,
    pipelined_fn: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Run checkpointed multi-series argument-layer generation across ready catalog series."""
    data_dir = Path(data_base_dir)
    if loaded_series_ids is None:
        loaded_series_ids = query_loaded_series_ids()

    classified = classify_catalog_series(
        data_dir,
        loaded_series_ids=loaded_series_ids,
        include_ruxin=include_ruxin,
        only_ruxin=only_ruxin,
        groups=groups,
        series_filter=series_filter,
        force=force,
    )
    counts = dict(Counter(r["readiness"] for r in classified))
    ready = [r for r in classified if r["readiness"] in ("ready_audio", "ready_video_with_slides")]

    resolved_state_path = state_path or (data_dir / "unit_argument_series" / "batch_state.json")
    state = _load_batch_state(resolved_state_path)

    # Filter out already completed_clean series in batch_state unless --force
    queue: list[dict[str, Any]] = []
    skipped_checkpoint: list[str] = []
    for rec in ready:
        prev = state["series"].get(rec["series_key"])
        if not force and prev and prev.get("status") == "completed_clean":
            skipped_checkpoint.append(rec["series_key"])
            continue
        queue.append(rec)

    if max_series is not None:
        queue = queue[: max(0, int(max_series))]

    if dry_run:
        return {
            "dry_run": True,
            "total_catalog_matched": len(classified),
            "readiness_counts": counts,
            "skipped_checkpoint": skipped_checkpoint,
            "queued_count": len(queue),
            "queued": queue,
            "blocked_or_skipped": [r for r in classified if r["readiness"] not in ("ready_audio", "ready_video_with_slides")],
        }

    executed: list[dict[str, Any]] = []
    for rec in queue:
        skey = rec["series_key"]
        t0 = time.time()
        entry_result: dict[str, Any] = {
            "series_key": skey,
            "catalog_id": rec["catalog_id"],
            "group": rec["group"],
            "sermon_count": rec["sermon_count"],
            "independent_lectures": rec["independent_lectures"],
            "phase": phase,
        }
        try:
            use_pipelined = (
                phase == "all"
                and phase_a_fn is None
                and phase_b_fn is None
            )
            if use_pipelined:
                pipe_fn = pipelined_fn or sup.run_series_pipelined
                res_all = pipe_fn(
                    skey,
                    title=rec["catalog_id"],
                    data_base_dir=data_dir,
                    workers=workers,
                    review_model=review_model,
                    wait_on_quota=wait_on_quota,
                    auto_load=auto_load,
                    independent_lectures=rec["independent_lectures"],
                )
                res_a = res_all.get("phase_a") or {}
                res_b = res_all.get("phase_b") or {}
                entry_result["pipelined"] = True
                entry_result["phase_a_units"] = res_a.get("unit_count")
                triage = res_b.get("triage") or {}
                blocked = int(triage.get("blocked_count") or 0)
                entry_result["unit_count"] = res_b.get("unit_count")
                entry_result["ready_for_db_count"] = triage.get("ready_for_db_count")
                entry_result["blocked_count"] = blocked
                entry_result["systemic_action_recommended"] = triage.get("systemic_action_recommended")
                entry_result["report_path"] = triage.get("report_path")
                entry_result["status"] = "completed_clean" if blocked == 0 else "needs_triage"
            else:
                fn_a = phase_a_fn or sup.run_phase_a
                fn_b = phase_b_fn or sup.run_phase_b
                if phase in ("a", "all"):
                    res_a = fn_a(
                        skey,
                        title=rec["catalog_id"],
                        data_base_dir=data_dir,
                        workers=workers,
                        independent_lectures=rec["independent_lectures"],
                    )
                    entry_result["phase_a_units"] = res_a.get("unit_count")
                if phase in ("b", "all"):
                    res_b = fn_b(
                        skey,
                        data_base_dir=data_dir,
                        review_model=review_model,
                        wait_on_quota=wait_on_quota,
                        workers=workers,
                        auto_load=auto_load,
                    )
                    triage = res_b.get("triage") or {}
                    blocked = int(triage.get("blocked_count") or 0)
                    entry_result["unit_count"] = res_b.get("unit_count")
                    entry_result["ready_for_db_count"] = triage.get("ready_for_db_count")
                    entry_result["blocked_count"] = blocked
                    entry_result["systemic_action_recommended"] = triage.get("systemic_action_recommended")
                    entry_result["report_path"] = triage.get("report_path")
                    entry_result["status"] = "completed_clean" if blocked == 0 else "needs_triage"
                else:
                    entry_result["status"] = "phase_a_done"
        except Exception as exc:
            entry_result["status"] = "failed"
            entry_result["error"] = f"{type(exc).__name__}: {exc}"
            entry_result["elapsed_s"] = round(time.time() - t0, 1)
            state["series"][skey] = entry_result
            _save_batch_state(resolved_state_path, state)
            executed.append(entry_result)
            if stop_on_error:
                break
            continue

        entry_result["elapsed_s"] = round(time.time() - t0, 1)
        state["series"][skey] = entry_result
        _save_batch_state(resolved_state_path, state)
        executed.append(entry_result)

    return {
        "dry_run": False,
        "state_path": str(resolved_state_path),
        "readiness_counts": counts,
        "skipped_checkpoint": skipped_checkpoint,
        "executed_count": len(executed),
        "executed": executed,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Checkpointed multi-series batch runner for argument-layer scaling")
    parser.add_argument("--data-base-dir", type=Path, default=sup.DEFAULT_DATA_BASE_DIR)
    parser.add_argument("--state-file", type=Path, default=None)
    parser.add_argument("--phase", choices=["a", "b", "all"], default="all")
    parser.add_argument("--groups", nargs="*", default=None, help="Filter by sermon_series.json group(s)")
    parser.add_argument("--series", nargs="*", default=None, help="Filter by specific series id/key(s)")
    parser.add_argument("--include-ruxin", action="store_true", help="Include Ruxin audio series")
    parser.add_argument("--only-ruxin", action="store_true", help="Run only Ruxin audio series")
    parser.add_argument("--max-series", type=int, default=None, help="Cap number of series processed in this run")
    parser.add_argument("--workers", type=int, default=2, help="Parallel unit workers per series")
    parser.add_argument("--review-model", default=sup.DEFAULT_REVIEW_MODEL)
    parser.add_argument("--no-wait-on-quota", action="store_true")
    parser.add_argument("--no-load", action="store_true", help="Disable auto PostgreSQL load for clean units")
    parser.add_argument("--dry-run", action="store_true", help="Print readiness inventory and queue without running")
    parser.add_argument("--force", action="store_true", help="Re-run even if already loaded or completed_clean")
    parser.add_argument("--stop-on-error", action="store_true")
    args = parser.parse_args(argv)

    res = run_series_batch(
        data_base_dir=args.data_base_dir,
        state_path=args.state_file,
        phase=args.phase,
        groups=args.groups,
        series_filter=args.series,
        include_ruxin=args.include_ruxin,
        only_ruxin=args.only_ruxin,
        max_series=args.max_series,
        workers=args.workers,
        review_model=args.review_model,
        wait_on_quota=not args.no_wait_on_quota,
        auto_load=not args.no_load,
        dry_run=args.dry_run,
        force=args.force,
        stop_on_error=args.stop_on_error,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
