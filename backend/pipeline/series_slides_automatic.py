"""Human-approved series-to-slides background queue and single-instance worker (#980).

Follows the same wake + flock + LaunchAgent recovery architecture as
``scripture_study_automatic.py``. Stops strictly at ``stage`` into
``wang-slide-previews/`` and never mutates ``published/catalog.json``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Callable

from backend.bible_study.paths import data_base_dir, load_env
from backend.pipeline import series_unit_slides_orchestrator as orchestrator
from backend.pipeline.chapter_preview_publish import catalog, inventory, promote, reviewed_media
from backend.pipeline.chapter_subunit_publish import preview_root
from backend.pipeline.worker_release import active_release_handoff_target, worker_python_and_cwd

LOG = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parents[2]
QUEUE_SCHEMA_VERSION = "series_slides_queue_v1"
DEFAULT_REVIEW_MODEL = "gemini-4-neon-high"
DEFAULT_WORKERS = 3


class SeriesNotReadyError(ValueError):
    """Raised when a series cannot be approved because units are not all ready/loaded."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=".queue-", delete=False) as tmp:
        tmp.write(json.dumps(payload, ensure_ascii=False, indent=2))
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, path)


def series_dir_for(data: Path, series_id: str) -> Path:
    if Path(series_id).name != series_id or not series_id.strip():
        raise ValueError(f"Invalid series_id: {series_id!r}")
    return Path(data) / "unit_argument_series" / series_id


def queue_path(data: Path, series_id: str) -> Path:
    return series_dir_for(data, series_id) / "slides-orchestrator" / "queue.json"


def state_path(data: Path, series_id: str) -> Path:
    return series_dir_for(data, series_id) / "slides-orchestrator" / "state.json"


def argument_fingerprint(series_dir: Path) -> str:
    """Cryptographic fingerprint of segmentation, unit arguments, and optional professor slides."""
    seg_path = series_dir / "segmentation.json"
    if not seg_path.is_file():
        raise FileNotFoundError(f"Missing segmentation.json in {series_dir}")
    seg = json.loads(seg_path.read_text(encoding="utf-8"))
    parts: list[Any] = [hashlib.sha256(seg_path.read_bytes()).hexdigest()]
    for u in seg.get("units") or []:
        uid = str(u["unit_id"])
        arg_p = series_dir / "units" / uid / "unit-argument.json"
        arg_sha = hashlib.sha256(arg_p.read_bytes()).hexdigest() if arg_p.is_file() else None
        prof_p = series_dir / "units" / uid / "professor-slides.json"
        prof_sha = hashlib.sha256(prof_p.read_bytes()).hexdigest() if prof_p.is_file() else None
        parts.append([uid, arg_sha, prof_sha])
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _summarize_unit_state(u_state: dict[str, Any], published_ver: str | None) -> dict[str, Any]:
    recs = u_state.get("recordings") or {}
    preview = u_state.get("preview") or {}
    preview_ver = preview.get("version") if isinstance(preview, dict) else None
    stage_blocked = isinstance(preview, dict) and preview.get("status") == "stage_blocked"

    rec_statuses = [str(r.get("status") or "pending") for r in recs.values()]
    error = None
    run_dir = None
    for r in recs.values():
        if r.get("run_dir"):
            run_dir = r["run_dir"]
        if r.get("error"):
            error = str(r["error"])
        elif r.get("findings"):
            f0 = r["findings"][0]
            error = f"{f0.get('slide', '')} {f0.get('criterion', '')}: {f0.get('evidence', '')}".strip()

    if preview_ver:
        status = "staged"
    elif stage_blocked:
        status = "stage_blocked"
        error = str(preview.get("error") or error or "stage blocked")
    elif any(s == "running" for s in rec_statuses):
        status = "running"
    elif rec_statuses and all(s == "passed" for s in rec_statuses):
        status = "passed"
    elif any(s in {"needs_attention", "needs_rca", "blocked", "interrupted"} for s in rec_statuses):
        status = "needs_attention"
    else:
        status = "pending"

    return {
        "status": status,
        "preview_version": preview_ver,
        "published_version": published_ver,
        "run_dir": run_dir,
        "error": error,
    }


def _is_slides_skipped(data: Path, series_id: str) -> bool:
    catalog_path = Path(data) / "config" / "sermon_series.json"
    if not catalog_path.is_file():
        return False
    try:
        entries = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    target = series_id.strip("\u200b ")
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("id") or "").strip("\u200b ") == target:
            return bool(entry.get("skip_slides"))
    return False


def series_slides_status(data: Path, series_id: str) -> dict[str, Any]:
    """Read-only status summary of a series's slide generation queue and unit progress."""
    sdir = series_dir_for(data, series_id)
    seg_path = sdir / "segmentation.json"
    unit_ids: list[str] = []
    if seg_path.is_file():
        seg = json.loads(seg_path.read_text(encoding="utf-8"))
        from backend.pipeline.series_unit_reader import _non_argument_unit_ids

        non_arg_ids = _non_argument_unit_ids(sdir)
        unit_ids = [str(u["unit_id"]) for u in seg.get("units") or [] if str(u["unit_id"]) not in non_arg_ids]
    if _is_slides_skipped(Path(data), series_id):
        return {
            "series_id": series_id,
            "status": "skipped",
            "unit_count": len(unit_ids),
            "passed_count": 0,
            "staged_count": 0,
            "published_count": 0,
            "stage_blocked_count": 0,
            "needs_attention_count": 0,
            "skip_slides": True,
        }
    current_fp = argument_fingerprint(sdir) if seg_path.is_file() else None

    qpath = queue_path(data, series_id)
    qdata = json.loads(qpath.read_text(encoding="utf-8")) if qpath.is_file() else None
    spath = state_path(data, series_id)
    sdata = json.loads(spath.read_text(encoding="utf-8")) if spath.is_file() else {}
    raw_units = sdata.get("units") or {}

    try:
        pub_series = catalog(Path(data)).get(series_id) or {}
    except Exception:  # noqa: BLE001
        pub_series = {}

    try:
        from backend.pipeline import scripture_study_automatic as study_auto
    except Exception:  # noqa: BLE001
        study_auto = None

    units_summary: dict[str, dict[str, Any]] = {}
    for uid in unit_ids:
        pub_row = pub_series.get(uid) or {}
        pub_ver = pub_row.get("version")
        u_sum = _summarize_unit_state(raw_units.get(uid) or {}, pub_ver)
        if u_sum["status"] == "pending" and pub_ver:
            u_sum["status"] = "staged"
            u_sum["preview_version"] = pub_ver
        study_status: str | None = None
        study_detail: str | None = None
        if pub_ver:
            if pub_row.get("study"):
                study_status = "published"
            elif pub_row.get("study_prepare") and study_auto is not None:
                try:
                    st = study_auto.state(data, study_auto.StudyRelease(series_id, uid, pub_ver))
                    study_status = str(st.get("status") or "queued")
                    study_detail = st.get("detail") or None
                except Exception:  # noqa: BLE001
                    study_status = "queued"
            elif pub_row.get("study_prepare"):
                study_status = "queued"
        elif u_sum["preview_version"] and study_auto is not None:
            try:
                from backend.pipeline.scripture_study_publish import study_path
                pver = u_sum["preview_version"]
                if study_path(data, series_id, pver).is_file():
                    study_status = "staged"
                else:
                    st = study_auto.state(data, study_auto.StudyRelease(series_id, uid, pver))
                    if st.get("status") != "queued" or (qdata and qdata.get("status") == "completed"):
                        study_status = str(st.get("status") or "queued")
                        study_detail = st.get("detail") or None
            except Exception:  # noqa: BLE001
                pass
        u_sum["study_status"] = study_status
        u_sum["study_detail"] = study_detail
        units_summary[uid] = u_sum

    unit_count = len(unit_ids)
    staged_count = sum(1 for u in units_summary.values() if u["status"] == "staged")
    passed_count = sum(1 for u in units_summary.values() if u["status"] in {"staged", "passed", "stage_blocked"})
    published_count = sum(1 for u in units_summary.values() if u["published_version"])
    stage_blocked_count = sum(1 for u in units_summary.values() if u["status"] == "stage_blocked")
    needs_attention_count = sum(1 for u in units_summary.values() if u["status"] == "needs_attention")
    study_ready_count = sum(1 for u in units_summary.values() if u.get("study_status") in {"published", "no_entries", "staged"})
    study_pending_count = sum(
        1 for u in units_summary.values()
        if u.get("study_status") in {"queued", "preparing", "retry_pending", "waiting_eval"}
    )
    study_review_required_count = sum(
        1 for u in units_summary.values()
        if u.get("study_status") in {"review_required", "call_unresolved", "source_changed"}
    )

    if qdata:
        status = str(qdata.get("status") or "queued")
        approved_fp = qdata.get("argument_fingerprint")
    elif unit_count > 0 and published_count == unit_count:
        status = "published"
        approved_fp = None
    elif unit_count > 0 and staged_count == unit_count:
        status = "completed"
        approved_fp = None
    else:
        status = "not_approved"
        approved_fp = None

    return {
        "series_id": series_id,
        "status": status,
        "approved_by": qdata.get("approved_by") if qdata else None,
        "approved_at": qdata.get("approved_at") if qdata else None,
        "argument_fingerprint": approved_fp,
        "current_argument_fingerprint": current_fp,
        "argument_changed": bool(approved_fp and current_fp and approved_fp != current_fp),
        "review_model": qdata.get("review_model") if qdata else DEFAULT_REVIEW_MODEL,
        "workers": qdata.get("workers") if qdata else DEFAULT_WORKERS,
        "unit_count": unit_count,
        "passed_count": passed_count,
        "staged_count": staged_count,
        "published_count": published_count,
        "stage_blocked_count": stage_blocked_count,
        "needs_attention_count": needs_attention_count,
        "study_ready_count": study_ready_count,
        "study_pending_count": study_pending_count,
        "study_review_required_count": study_review_required_count,
        "started_at": qdata.get("started_at") if qdata else None,
        "finished_at": qdata.get("finished_at") if qdata else None,
        "error": qdata.get("error") if qdata else None,
        "units": units_summary,
    }


def _default_unready_units(data: Path, series_id: str) -> list[str]:
    from backend.pipeline import series_unit_reader

    detail = series_unit_reader.get_series(Path(data), series_id)
    unready: list[str] = []
    for u in detail.get("units") or []:
        if u.get("non_argument"):
            continue
        if not u.get("ready") or not u.get("loaded_in_db"):
            unready.append(str(u["unit_id"]))
    return unready


def wake(data: Path, *, active_release_file: Path | None = None) -> None:
    """Spawn detached background worker after queue commit; failures leave work queued."""
    root = preview_root(Path(data))
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    python_exe, cwd = worker_python_and_cwd(
        REPO_ROOT,
        active_release_file=active_release_file,
        data_dir=Path(data),
    )
    env = os.environ.copy()
    path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for extra in ("/opt/homebrew/bin", "/usr/local/bin"):
        if extra not in path_parts and os.path.isdir(extra):
            path_parts.insert(0, extra)
    env["PATH"] = os.pathsep.join(path_parts)
    try:
        with (root / "slides-worker.log").open("ab") as log:
            subprocess.Popen(
                [python_exe, "-m", "backend.pipeline.series_slides_automatic", "--data", str(Path(data).resolve())],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
    except OSError:
        LOG.exception("Slides queue work remains recorded after failed wake()")


def approve_and_enqueue(
    data: Path,
    series_id: str,
    *,
    approved_by: str,
    retry_failed_only: bool = False,
    workers: int = DEFAULT_WORKERS,
    review_model: str = DEFAULT_REVIEW_MODEL,
    wake_worker: bool = True,
    unready_units_fn: Callable[[Path, str], list[str]] | None = None,
) -> dict[str, Any]:
    """Record human approval for a completed series and enqueue its unit-mode slide run."""
    data = Path(data)
    if approved_by == "auto_all_units_loaded" and _is_slides_skipped(data, series_id):
        return series_slides_status(data, series_id)
    sdir = series_dir_for(data, series_id)
    if not (sdir / "segmentation.json").is_file():
        raise FileNotFoundError(f"Unknown series: {series_id}")

    check_unready = unready_units_fn or _default_unready_units
    unready = check_unready(data, series_id)
    if unready:
        raise SeriesNotReadyError(f"系列尚有 {len(unready)} 個單元未完成論證或未入庫：{', '.join(unready)}")

    fp = argument_fingerprint(sdir)
    qpath = queue_path(data, series_id)
    existing = json.loads(qpath.read_text(encoding="utf-8")) if qpath.is_file() else None
    if (
        existing
        and existing.get("status") in {"queued", "running"}
        and existing.get("argument_fingerprint") == fp
        and not retry_failed_only
    ):
        if wake_worker:
            wake(data)
        return series_slides_status(data, series_id)

    retry_only_units: list[str] | None = None
    if retry_failed_only:
        cur = series_slides_status(data, series_id)
        retry_only_units = [uid for uid, info in cur["units"].items() if info["status"] != "staged"]
        if not retry_only_units:
            return cur

    payload = {
        "schema_version": QUEUE_SCHEMA_VERSION,
        "series_id": series_id,
        "status": "queued",
        "approved_by": approved_by or "admin",
        "approved_at": _now_iso(),
        "argument_fingerprint": fp,
        "review_model": review_model,
        "unit_mode": True,
        "workers": max(1, min(int(workers), orchestrator.MAX_WORKERS)),
        "retry_only_units": retry_only_units,
        "started_at": None,
        "finished_at": None,
        "worker_pid": None,
        "error": None,
    }
    _atomic_write_json(qpath, payload)
    if wake_worker:
        wake(data)
    return series_slides_status(data, series_id)


def _next_pending_queue(data: Path) -> tuple[Path, dict[str, Any]] | None:
    base = Path(data) / "unit_argument_series"
    if not base.is_dir():
        return None
    candidates: list[tuple[tuple[int, str, str], Path, dict[str, Any]]] = []
    for qpath in base.glob("*/slides-orchestrator/queue.json"):
        try:
            qdata = json.loads(qpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        status = qdata.get("status")
        if status not in {"queued", "running"}:
            continue
        # Interrupted "running" job recovers before newer queued jobs; otherwise FIFO by approved_at.
        priority = (0 if status == "running" else 1, str(qdata.get("approved_at") or ""), str(qdata.get("series_id") or ""))
        candidates.append((priority, qpath, qdata))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    _, qpath, qdata = candidates[0]
    return qpath, qdata


def _unresolved_blocking_series(data: Path) -> list[dict[str, Any]]:
    """Return prior series halted in needs_attention/stage_blocked that must be closed before starting another."""
    base = Path(data) / "unit_argument_series"
    if not base.is_dir():
        return []
    blocking: list[dict[str, Any]] = []
    for qpath in sorted(base.glob("*/slides-orchestrator/queue.json")):
        try:
            qdata = json.loads(qpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if qdata.get("status") in {"needs_attention", "stage_blocked"}:
            blocking.append(qdata)
    return blocking


def verify_completed_series_previews(data: Path, series_id: str) -> list[str]:
    """Verify every unit in `series_id` has a live preview file, valid media, and appears in inventory()."""
    data = Path(data).resolve()
    root = preview_root(data)
    spath = state_path(data, series_id)
    if not spath.is_file():
        return [f"{series_id}: state.json missing"]
    try:
        state = json.loads(spath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{series_id}: unreadable state.json ({exc})"]
    units = state.get("units") or {}
    if not units:
        return [f"{series_id}: no units in state.json"]

    inv_by_series = {entry["id"]: entry for entry in inventory(data)}
    inv_entry = inv_by_series.get(series_id)
    inv_units = {u["id"]: u for u in (inv_entry.get("units") or [])} if inv_entry else {}

    problems: list[str] = []
    media_cache: dict[str, str | None] = {}
    for uid, ustate in sorted(units.items()):
        ver = ((ustate or {}).get("preview") or {}).get("version")
        if not ver:
            problems.append(f"{uid}: missing preview.version in state.json")
            continue
        pfile = root / f"{ver}.json"
        if not pfile.is_file():
            problems.append(f"{uid}: preview file {ver[:12]}.json missing from wang-slide-previews")
            continue
        try:
            payload = json.loads(pfile.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{uid}: unreadable preview file {ver[:12]}.json ({exc})")
            continue
        sections = (payload.get("playback") or {}).get("sections") or []
        sermon_count = 0
        for section in sections:
            for row in section.get("sermons") or []:
                sermon_count += 1
                if not row.get("slides") or not row.get("stretches"):
                    problems.append(f"{uid}: preview {ver[:12]} missing slides or stretches")
                title = row.get("transcript_id")
                if title:
                    if title not in media_cache:
                        media_cache[title] = reviewed_media(data, title)
                    expected_media = media_cache[title]
                    got_media = row.get("media_url") if row.get("audio_revision") else None
                    if expected_media != got_media:
                        problems.append(f"{uid}: preview {ver[:12]} media mismatch ({got_media} != {expected_media})")
        if sermon_count == 0:
            problems.append(f"{uid}: preview {ver[:12]} has no sermons")
        inv_unit = inv_units.get(uid)
        choice_versions = {c.get("version") for c in (inv_unit.get("choices") or [])} if inv_unit else set()
        if ver not in choice_versions:
            problems.append(f"{uid}: preview {ver[:12]} missing from /admin/wang/slide-previews inventory()")
    return problems


def auto_publish_completed_series(data: Path, series_id: str) -> int:
    """Publish a 100%-verified completed series into published/catalog.json with study_prepare=True.

    Any pre-staged Stage 3 study entries are compiled and published atomically in the same
    commit; remaining units are marked `study_prepare=True` so `scripture_study_automatic`
    auto-publishes them once they pass independent review.
    """
    data = Path(data).resolve()
    spath = state_path(data, series_id)
    state = json.loads(spath.read_text(encoding="utf-8"))
    selected = {
        uid: ustate["preview"]["version"]
        for uid, ustate in sorted((state.get("units") or {}).items())
    }
    existing = catalog(data).get(series_id, {})
    previous = {uid: (existing.get(uid) or {}).get("version") for uid in selected}
    return promote(
        data,
        series_id,
        selected,
        whole=True,
        previous=previous,
        apply=True,
        prepare_study=True,
    )


def process_queue(
    data: Path,
    *,
    orchestrate_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
    max_series: int | None = None,
    block_on_unresolved: bool = True,
    verify_previews: bool | None = None,
    auto_publish: bool | None = None,
    active_release_file: Path | None = None,
    wake_fn: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """Drain queued series one at a time under a global non-blocking flock.

    When `block_on_unresolved=True` (default), refuses to kick off a newly queued
    series while any earlier series remains in `needs_attention` or `stage_blocked`
    so systemic defects are triaged and fixed before propagating across series.
    """
    data = Path(data).resolve()
    root = preview_root(data)
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    lock_path = root / "slides-worker.lock"
    processed: list[dict[str, Any]] = []
    handoff_target: Path | None = None
    do_verify = (orchestrate_fn is None) if verify_previews is None else bool(verify_previews)
    do_auto_publish = (orchestrate_fn is None) if auto_publish is None else bool(auto_publish)

    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"locked": True, "processed": []}

        run_orch = orchestrate_fn or orchestrator.orchestrate
        while max_series is None or len(processed) < max_series:
            target = active_release_handoff_target(REPO_ROOT, active_release_file=active_release_file)
            if target is not None:
                handoff_target = target
                LOG.info("Active release switched to %s; handing off slides worker", target)
                break
            nxt = _next_pending_queue(data)
            if nxt is None:
                break
            qpath, qdata = nxt
            if block_on_unresolved and qdata.get("status") == "queued":
                blocking = [b for b in _unresolved_blocking_series(data) if b.get("series_id") != qdata.get("series_id")]
                if blocking:
                    return {
                        "locked": False,
                        "processed": processed,
                        "blocked_by": [str(b.get("series_id") or "") for b in blocking],
                    }
            series_id = str(qdata["series_id"])
            sdir = series_dir_for(data, series_id)
            qdata["status"] = "running"
            qdata["started_at"] = qdata.get("started_at") or _now_iso()
            qdata["worker_pid"] = os.getpid()
            qdata["error"] = None
            _atomic_write_json(qpath, qdata)

            cfg: dict[str, Any] = {
                "series": series_id,
                "series_dir": str(sdir),
                "unit_mode": bool(qdata.get("unit_mode", True)),
            }
            if qdata.get("retry_only_units"):
                cfg["only_units"] = list(qdata["retry_only_units"])

            workers = max(1, min(int(qdata.get("workers") or DEFAULT_WORKERS), orchestrator.MAX_WORKERS))
            review_model = str(qdata.get("review_model") or DEFAULT_REVIEW_MODEL)
            err_msg: str | None = None
            try:
                if orchestrate_fn is None and not os.getenv("TYPESAFE_API_KEY"):
                    raise RuntimeError("TYPESAFE_API_KEY is required in production .env before starting PPT generation")
                run_orch(
                    cfg,
                    data_dir=data,
                    workers=workers,
                    do_run=True,
                    do_stage=True,
                    wait_on_quota=True,
                    unit_mode=bool(qdata.get("unit_mode", True)),
                    review_model=review_model,
                )
            except Exception as exc:  # noqa: BLE001
                err_msg = f"{type(exc).__name__}: {exc}"
                LOG.exception("Slides orchestrator failed for %s", series_id)

            summary = series_slides_status(data, series_id)
            if err_msg:
                final_status = "needs_attention"
            elif summary["unit_count"] > 0 and summary["staged_count"] == summary["unit_count"]:
                integrity_errors = verify_completed_series_previews(data, series_id) if do_verify else []
                if integrity_errors:
                    final_status = "stage_blocked"
                    err_msg = "Preview integrity check failed: " + "; ".join(integrity_errors[:5])
                elif do_auto_publish:
                    try:
                        auto_publish_completed_series(data, series_id)
                        final_status = "completed"
                    except Exception as exc:  # noqa: BLE001
                        final_status = "stage_blocked"
                        err_msg = f"Auto-publish failed: {type(exc).__name__}: {exc}"
                        LOG.exception("Auto-publish failed for %s", series_id)
                else:
                    final_status = "completed"
            elif summary["needs_attention_count"] > 0:
                final_status = "needs_attention"
            elif summary["stage_blocked_count"] > 0 and summary["passed_count"] == summary["unit_count"]:
                final_status = "stage_blocked"
            else:
                final_status = "needs_attention"

            qdata["status"] = final_status
            qdata["finished_at"] = _now_iso()
            qdata["worker_pid"] = None
            qdata["retry_only_units"] = None
            qdata["error"] = err_msg
            _atomic_write_json(qpath, qdata)
            processed.append({"series_id": series_id, "status": final_status, "error": err_msg})
            if final_status == "completed" and orchestrate_fn is None:
                try:
                    from backend.pipeline import scripture_study_automatic as study_auto
                    study_auto.wake(data)
                except Exception:  # noqa: BLE001
                    LOG.exception("Failed to wake scripture_study_automatic after %s completed preview staging", series_id)

    if handoff_target is not None:
        if wake_fn is not None:
            wake_fn(data)
        else:
            wake(data, active_release_file=active_release_file)
        return {"locked": False, "processed": processed, "handoff_release": str(handoff_target)}

    return {"locked": False, "processed": processed}


def main(argv: list[str] | None = None) -> int:
    load_env()
    parser = argparse.ArgumentParser(description="Drain human-approved series slide generation queue")
    parser.add_argument("--data", type=Path, default=None, help="Override DATA_BASE_DIR")
    args = parser.parse_args(argv)
    data = (args.data or data_base_dir()).resolve()
    result = process_queue(data)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
