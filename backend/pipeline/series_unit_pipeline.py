"""Two-phase series-to-unit argument pipeline (Phase A: GPT+Jev, Phase B: subscription reviewer).

Decouples high-volume GPT/Jev generation & prefiltering (Phase A) from
verification (Phase B):
  - Phase A (GPT ``gpt-6.1-sol`` + Jev):
      1. Layer 1 series segmentation (``series_unit_segmentation``)
      2. Unit planning & argument extraction (``claim_unit_plan`` + ``claim_unit_argument``)
      3. Fidelity prefilter (``argument_fidelity`` prefilter via Jev)
      4. Round-trip Stage 1 blind reconstruction (``argument_roundtrip_verify`` stage1_only)
  - Phase B (default ``gemini-4-neon-high`` via ``agy`` subscription; switchable via
    ``--review-model`` to ``claude-opus-5-5`` or ``failover``):
      1. Fidelity judge (``argument_fidelity.run_judge`` -> ``fidelity_summary.json``)
      2. Round-trip Stage 2 & 3 (``argument_roundtrip_verify`` reusing Stage 1 ->
         ``roundtrip_diff.json`` & optional ``roundtrip_attribution.json``)
  - Optional ``--load``: loads active units into PostgreSQL via ``unit_argument_load``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import queue
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from backend.pipeline import argument_source
from backend.pipeline import argument_fidelity as fidelity
from backend.pipeline import argument_roundtrip_verify as roundtrip
from backend.pipeline import claim_unit_argument as unit_arg
from backend.pipeline import claim_unit_plan as unit_plan
from backend.pipeline import evidence_refresh as artifacts
from backend.pipeline.detailed_knowledge_extraction_runner import _atomic_artifact_write
from backend.pipeline import failover_judge_client as failover
from backend.pipeline import series_unit_segmentation as seg

DEFAULT_DATA_BASE_DIR = Path("/opt/homebrew/var/www/church/web/data")
DEFAULT_GPT_MODEL = "gpt-6.1-sol"
DEFAULT_OPUS_MODEL = "claude-opus-5-5"
DEFAULT_REVIEW_MODEL = fidelity.JUDGE_MODEL

SERIES_PRESETS: dict[str, dict[str, str]] = {
    "2021-nysc-matthew-8": {"title": "2021 NYSC 專題：馬太福音釋經（八)"},
    "2011-nysc-matthew-2": {
        "title": "2011 NYSC 專題：馬太福音釋經（二）",
        "prefix": "2011 NYSC 專題：馬太福音釋經（二）",
    },
    "2012-nysc-matthew-3": {
        "title": "2012 NYSC 專題：馬太福音釋經（三）",
        "prefix": "2012 NYSC 專題：馬太福音釋經（三）",
    },
    "2014-nysc-matthew-4": {
        "title": "2014 NYSC 專題：馬太福音釋經（四）",
        "prefix": "2016 NYSC 專題：馬太福音釋經（四）",
    },
    "2016-nysc-matthew-5": {
        "title": "2016 NYSC 專題：馬太福音釋經（五）",
        "prefix": "2016 NYSC 專題：馬太福音釋經（五）",
    },
    "2017-nysc-matthew-6": {
        "title": "2017 NYSC 專題：馬太福音釋經（六）",
        "prefix": "2017 NYSC 專題：馬太福音釋經（六）",
    },
    "2018-nysc-matthew-7": {
        "title": "2018 NYSC 專題：馬太福音釋經（七）",
        "prefix": "2018 NYSC 專題：馬太福音釋經（七）",
    },
    "2022-nysc-matthew-9": {"title": "2022年 NYSC 專題：馬太福音釋經（九）"},
    "2007-matthew-24-28": {"title": "马太福音 24-28 释经"},
}


def _natural_lecture_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)$", path.stem.strip())
    return (int(m.group(1)) if m else 0, path.stem)


def discover_lecture_specs(
    series_id: str,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    *,
    title: Optional[str] = None,
    lecture_paths: Optional[list[Path]] = None,
    snapshot_dir: Path | None = None,
    require_confirmed_visuals: bool = True,
) -> tuple[str, list[seg.LectureSpec]]:
    """Resolve ordered catalog items and freeze the argument-source API responses."""
    preset = SERIES_PRESETS.get(series_id, {})
    resolved_title = title or preset.get("title") or series_id
    # Legacy filename arguments identify items. A catalogued series always
    # retains its complete membership and the catalog's teaching order.
    explicit = [p.stem for p in sorted(map(Path, lecture_paths or []), key=_natural_lecture_key)]
    catalog_id = preset.get("prefix") or preset.get("title") or title or series_id
    catalog_path = data_base_dir / "config" / "sermon_series.json"
    catalog = json.loads(catalog_path.read_bytes()) if catalog_path.exists() else []
    matches = [entry for entry in catalog if entry["id"].strip("\u200b ") == catalog_id.strip("\u200b ")]
    if len(matches) == 1:
        items = matches[0]["sermons"]
        if explicit and sorted(explicit) != sorted(items):
            raise ValueError(f"lecture selection differs from the complete series {catalog_id!r}")
    elif explicit and not preset and not matches:
        items = explicit
    else:
        raise ValueError(f"Expected one series in the catalog for {catalog_id!r}")
    if not items or len(set(items)) != len(items):
        raise ValueError(f"Empty or duplicate lecture list for {series_id!r}")
    if not require_confirmed_visuals and snapshot_dir is None:
        raise ValueError("preview sources need a separate offline snapshot directory")
    folder = snapshot_dir or data_base_dir / "unit_argument_series" / series_id / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    specs = []
    for idx, item in enumerate(items, 1):
        package = argument_source.build_argument_source_package(
            data_base_dir, item, require_confirmed_visuals=require_confirmed_visuals)
        raw = json.dumps(package, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(raw).hexdigest()
        path = (folder / f"L{idx}-{digest}.json").resolve()
        if path.exists():
            if path.read_bytes() != raw:
                raise ValueError(f"argument source snapshot changed: {path}")
        else:
            _atomic_artifact_write(path, raw)
        specs.append(seg.LectureSpec(f"L{idx}", item, path, package["visual_source_attestations"]))
    return resolved_title, specs


def _build_gpt_client(model: str = DEFAULT_GPT_MODEL) -> Any:
    from dotenv import load_dotenv
    from backend.pipeline.codex_subscription_client import CodexSubscriptionClient

    load_dotenv(".env")
    client = CodexSubscriptionClient(model=model, reasoning_effort="medium")
    client.capture_usage_events = True
    return client


def _build_opus_clients(model: str = DEFAULT_OPUS_MODEL) -> tuple[Any, Any]:
    from dotenv import load_dotenv
    from backend.pipeline.claude_subscription_client import ClaudeSubscriptionClient

    load_dotenv(".env")
    judge_client = ClaudeSubscriptionClient(model=model, reasoning_effort="high")
    attr_client = ClaudeSubscriptionClient(model=model, reasoning_effort="medium")
    return judge_client, attr_client


def _build_review_clients(model: str = DEFAULT_REVIEW_MODEL) -> tuple[Any, Any]:
    from dotenv import load_dotenv

    load_dotenv(".env")
    judge_client = fidelity.build_review_client(model, claude_reasoning_effort="high")
    attr_client = fidelity.build_review_client(model, claude_reasoning_effort="medium")
    return judge_client, attr_client


class QuotaWaitingClient:
    """Wrap a subscription client to sleep until quota reset and retry on transient errors."""

    def __init__(
        self,
        inner: Any,
        *,
        sleep_fn: Any = time.sleep,
        max_quota_waits: int = 24,
        max_transient_retries: int = 3,
        transient_backoff_seconds: float = 30.0,
    ) -> None:
        self.inner = inner
        self.model = getattr(inner, "model", DEFAULT_OPUS_MODEL)
        self.backend = getattr(inner, "backend", "claude_subscription")
        self.sleep_fn = sleep_fn
        self.max_quota_waits = max_quota_waits
        self.max_transient_retries = max_transient_retries
        self.transient_backoff_seconds = transient_backoff_seconds

    @property
    def call_artifacts(self) -> Any:
        return getattr(self.inner, "call_artifacts", None)

    @call_artifacts.setter
    def call_artifacts(self, value: Any) -> None:
        self._base_call_artifacts = Path(value) if value is not None else None
        self.inner.call_artifacts = value

    def _rotate_call_artifacts(self, suffix: str) -> None:
        base = getattr(self, "_base_call_artifacts", None)
        if base is not None:
            self.inner.call_artifacts = base.parent / f"{base.name}__{suffix}"

    def generate_json(self, system_prompt: str, user_prompt: str, json_schema: dict[str, Any], **kwargs) -> Any:
        quota_waits = 0
        transient_retries = 0
        while True:
            try:
                return self.inner.generate_json(system_prompt, user_prompt, json_schema, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if failover.is_quota_error(exc):
                    quota_waits += 1
                    if quota_waits > self.max_quota_waits:
                        raise
                    wait_s = failover.reset_seconds(str(exc))
                    print(
                        f"[quota-wait] {self.model} quota exhausted; sleeping {int(wait_s)}s before retry "
                        f"({quota_waits}/{self.max_quota_waits})",
                        flush=True,
                    )
                    self._rotate_call_artifacts(f"quota_{quota_waits}")
                    self.sleep_fn(wait_s)
                    continue
                transient_retries += 1
                if transient_retries > self.max_transient_retries:
                    raise
                print(
                    f"[retry] {self.model} transient error ({transient_retries}/{self.max_transient_retries}): "
                    f"{exc}; sleeping {int(self.transient_backoff_seconds)}s",
                    flush=True,
                )
                self._rotate_call_artifacts(f"retry_{quota_waits}_{transient_retries}")
                self.sleep_fn(self.transient_backoff_seconds)


def _unit_dirs(series_dir: Path) -> list[Path]:
    units_root = series_dir / "units"
    if not units_root.exists():
        return []
    return sorted(
        (d for d in units_root.iterdir() if d.is_dir() and not d.name.endswith("_bak")),
        key=lambda d: d.name,
    )


def _write_fidelity_summary(unit_dir: Path, final_report: dict[str, Any], elapsed_s: float) -> Path:
    total = int(final_report.get("records") or 0)
    findings = list(final_report.get("findings") or [])
    changed = sum(1 for f in findings if f.get("verdict") == "changed")
    added = sum(1 for f in findings if f.get("verdict") == "added")
    summary = {
        "total_nodes": total,
        "faithful": max(0, total - len(findings)),
        "changed": changed,
        "added": added,
        "seconds": round(elapsed_s, 1),
        "findings": findings,
    }
    out_path = unit_dir / "fidelity_summary.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def _catalog_series_entry(
    series_id: str,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    *,
    title: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    preset = SERIES_PRESETS.get(series_id, {})
    catalog_id = preset.get("prefix") or preset.get("title") or title or series_id
    catalog_path = data_base_dir / "config" / "sermon_series.json"
    if not catalog_path.exists():
        return None
    catalog = json.loads(catalog_path.read_bytes())
    matches = [entry for entry in catalog if entry["id"].strip("\u200b ") == catalog_id.strip("\u200b ")]
    return matches[0] if len(matches) == 1 else None


def prepare_series_units(
    series_id: str, *, data_base_dir: Path = DEFAULT_DATA_BASE_DIR, title: str | None = None,
    lecture_paths: list[Path] | None = None, gpt_client: Any = None,
    offline_dir: Path | None = None, include_unconfirmed: bool = False,
    independent_lectures: bool | None = None,
) -> dict[str, Path]:
    """Segment the entire source series and return manifests for subsequent unit selection."""
    series_root = data_base_dir / "unit_argument_series"
    if include_unconfirmed and (offline_dir is None or offline_dir.resolve().is_relative_to(series_root.resolve())):
        raise ValueError("unconfirmed slides require an offline directory outside unit_argument_series")
    series_dir = offline_dir or series_root / series_id
    units_root = series_dir / "units"
    seg_path = series_dir / "segmentation.json"

    resolved_title, specs = discover_lecture_specs(
        series_id, data_base_dir, title=title, lecture_paths=lecture_paths,
        snapshot_dir=series_dir / "sources", require_confirmed_visuals=not include_unconfirmed,
    )
    if independent_lectures is None:
        cat_entry = _catalog_series_entry(series_id, data_base_dir, title=title)
        independent_lectures = bool(cat_entry.get("independent_lectures")) if cat_entry else False
    projected = seg.load_series(resolved_title, specs)
    if seg_path.exists():
        segmentation = json.loads(seg_path.read_bytes())
        current = [(lec.spec.lecture, lec.spec.source_id, lec.file_sha256) for lec in projected.lectures]
        saved = [(src["lecture"], src["source_id"], src["sha256"]) for src in segmentation["sources"]]
        if current != saved:
            raise ValueError("saved segmentation differs from current series API sources")
    else:
        gpt = gpt_client or _build_gpt_client()
        cache_dir = series_dir / ".seg_cache"
        cards = seg.build_paragraph_cards(projected, gpt, cache_dir)
        segmentation = seg.segment_series(
            projected,
            cards,
            gpt,
            cache_dir,
            **({"independent_lectures": True} if independent_lectures else {}),
        )
        if not independent_lectures:
            seam_findings = seg.verify_split_seams(projected, segmentation, cards, gpt, cache_dir)
            if seam_findings:
                (series_dir / "seam_verify.json").write_text(
                    json.dumps(seam_findings, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        series_dir.mkdir(parents=True, exist_ok=True)
        _atomic_artifact_write(seg_path, json.dumps(segmentation, ensure_ascii=False, indent=2).encode())
    return seg.compile_unit_manifests(projected, segmentation, units_root)


def run_phase_a(
    series_id: str,
    *,
    title: Optional[str] = None,
    lecture_paths: Optional[list[Path]] = None,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    gpt_client: Any = None,
    skip_roundtrip_stage1: bool = False,
    workers: int = 1,
    unit_ids: Optional[list[str]] = None,
    independent_lectures: Optional[bool] = None,
    on_unit_complete: Optional[Callable[[Path], None]] = None,
) -> dict[str, Any]:
    """Run Phase A (GPT + Jev only, zero Opus, zero Gemini) for one series, or only ``unit_ids``."""
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    manifests = prepare_series_units(
        series_id,
        data_base_dir=data_base_dir,
        title=title,
        lecture_paths=lecture_paths,
        gpt_client=gpt_client,
        independent_lectures=independent_lectures,
    )
    # Step A2-A4: Unit plan, unit argument, fidelity prefilter, round-trip stage 1
    def process_unit(unit_dir: Path) -> dict[str, Any]:
        # Each worker thread uses its own client so call_artifacts never races.
        unit_gpt = gpt_client or _build_gpt_client()
        ports = artifacts.Models(unit_gpt, unit_dir)
        if not (unit_dir / "unit-plan.json").exists():
            unit_plan.run(unit_dir / "unit-manifest.json", unit_dir, ports)
        if not (unit_dir / "unit-argument.json").exists():
            unit_arg.run(unit_dir, unit_dir, ports)

        candidate = json.loads((unit_dir / "unit-argument.json").read_text(encoding="utf-8"))
        fid_dir = unit_dir / "fidelity"
        prefilter_path = fid_dir / "prefilter.json"
        if not prefilter_path.exists():
            rows = fidelity.records(candidate)
            risk = fidelity.prefilter(rows, fid_dir, ports)
            pre = fidelity.prefilter_report(rows, risk, candidate=candidate)
            pre["usage"] = fidelity.usage(fid_dir)
            fid_dir.mkdir(parents=True, exist_ok=True)
            prefilter_path.write_text(json.dumps(pre, ensure_ascii=False, indent=1), encoding="utf-8")
        else:
            pre = json.loads(prefilter_path.read_text(encoding="utf-8"))

        rt_summary = None
        if not skip_roundtrip_stage1:
            rt_dir = unit_dir / "roundtrip"
            rt_summary = roundtrip.run_verification(
                unit_dir / "unit-argument.json",
                rt_dir,
                stage1_only=True,
                reuse_stage1=True,
                reconstructor_client=unit_gpt,
            )

        if on_unit_complete is not None:
            on_unit_complete(unit_dir)

        return {
            "unit_id": unit_dir.name,
            "records": pre.get("records", 0),
            "needs_look": len(pre.get("needs_look") or []),
            "stage1_gaps": rt_summary.get("stage1_gaps") if rt_summary else None,
        }

    unit_dirs = [path.parent for path in manifests.values()]
    if unit_ids:
        unknown = sorted(set(unit_ids) - {d.name for d in unit_dirs})
        if unknown:
            raise ValueError(f"unknown units: {unknown}")
        unit_dirs = [d for d in unit_dirs if d.name in set(unit_ids)]
    max_workers = max(1, int(workers))
    if max_workers == 1 or len(unit_dirs) <= 1:
        unit_summaries = [process_unit(d) for d in unit_dirs]
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            unit_summaries = list(pool.map(process_unit, unit_dirs))

    return {
        "phase": "a",
        "series_id": series_id,
        "series_dir": str(series_dir),
        "unit_count": len(unit_summaries),
        "units": unit_summaries,
    }


def recheck_fidelity(
    series_id: str,
    unit_ids: list[str],
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    gpt_client: Any = None,
    opus_judge_client: Any = None,
    review_model: str = DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = False,
) -> dict[str, Any]:
    """Prefilter and judge again from the saved unit candidate, reading no live source.

    For a unit whose candidate changed after Phase A (``unit_claim_trim``): the saved lecture snapshot is the
    source of record, so the live Editor is not consulted. Unchanged requests replay from their saved answers;
    only changed ones are sent. The round-trip files are not touched. A prefilter that still binds to the candidate
    is reused; the summary must be moved aside first."""
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    judge_client = opus_judge_client or _build_review_clients(review_model)[0]
    if wait_on_quota and not isinstance(judge_client, QuotaWaitingClient):
        judge_client = QuotaWaitingClient(judge_client)
    out = []
    for unit_id in unit_ids:
        unit_dir = series_dir / "units" / unit_id
        candidate = json.loads((unit_dir / "unit-argument.json").read_text(encoding="utf-8"))
        fid_dir = unit_dir / "fidelity"
        if (unit_dir / "fidelity_summary.json").exists():
            raise ValueError(f"{unit_id}: fidelity files already describe a candidate; move them aside first")
        rows = fidelity.records(candidate)
        prefilter_path = fid_dir / "prefilter.json"
        if prefilter_path.exists():
            # A prefilter that still binds to this exact candidate and records is kept: Jev is not asked again.
            fidelity.verify_prefilter_binding(json.loads(prefilter_path.read_text(encoding="utf-8")), candidate, rows)
        else:
            ports = artifacts.Models(gpt_client or _build_gpt_client(), unit_dir)
            pre = fidelity.prefilter_report(rows, fidelity.prefilter(rows, fid_dir, ports), candidate=candidate)
            pre["usage"] = fidelity.usage(fid_dir)
            fid_dir.mkdir(parents=True, exist_ok=True)
            prefilter_path.write_text(json.dumps(pre, ensure_ascii=False, indent=1), encoding="utf-8")
        t0 = time.time()
        final_report = fidelity.run_judge(candidate, fid_dir, judge_client)
        summary = _write_fidelity_summary(unit_dir, final_report, time.time() - t0)
        data = json.loads(Path(summary).read_text(encoding="utf-8"))
        out.append({"unit_id": unit_id, "faithful": data.get("faithful"), "total": data.get("total_nodes"),
                    "changed": data.get("changed"), "added": data.get("added")})
    return {"phase": "recheck", "series_id": series_id, "units": out}


_BLOCKING_SEVERITIES = {"high", "medium"}
_SCHEDULING_CUES = (
    "场务", "場務", "进度", "進度", "明天再", "延后", "延後",
    "先不讲", "先不講", "等一下", "下次再", "留到后面", "留到後面", "课程安排", "課程安排",
)
_RECONSTRUCTOR_META_CUES = (
    "图结构", "圖結構", "节点", "節點", "边方向", "邊方向", "连边", "連邊",
    "输入图", "輸入圖", "模块", "模組", "component", "[GAP", "GAP:", "重构", "重構",
)


def _blocking_items(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "high").strip().lower()
        if sev in _BLOCKING_SEVERITIES:
            out.append(item)
    return out


def unit_is_clean(fid_summary: dict[str, Any], rt_diff: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return ``(True, [])`` iff a unit meets the tiered auto-DB-load gate.

    Tiered gate (#977):
      - Fidelity: zero findings (``faithful == total_nodes``, ``changed == 0``, ``added == 0``).
      - Round-trip: ``summary_metrics`` present, ``core_units_missing == 0``, and zero
        ``high``/``medium`` items in ``core_argument_omissions`` or ``stance_and_logic_distortions``.
      - Benign ``low``-severity omissions/distortions and ``non_argument_noise`` (e.g. ``noise_count=1``
        from reconstructor meta-commentary) do not block auto-load; they are still surfaced in
        ``review_triage.json`` for post-run review.
    """
    reasons: list[str] = []
    total_nodes = int(fid_summary.get("total_nodes") or 0)
    faithful = int(fid_summary.get("faithful") or 0)
    changed = int(fid_summary.get("changed") or 0)
    added = int(fid_summary.get("added") or 0)
    findings = fid_summary.get("findings") or []
    if total_nodes <= 0 or faithful != total_nodes or changed != 0 or added != 0 or findings:
        reasons.append(
            f"fidelity unresolved (faithful={faithful}/{total_nodes}, changed={changed}, added={added}, findings={len(findings)})"
        )
    metrics = rt_diff.get("summary_metrics") if isinstance(rt_diff, dict) else None
    if not isinstance(metrics, dict) or not metrics:
        reasons.append("roundtrip summary_metrics missing")
    else:
        missing = int(metrics.get("core_units_missing") or 0)
        if missing != 0:
            reasons.append(f"roundtrip core_units_missing={missing}")

        has_omission_list = isinstance(rt_diff.get("core_argument_omissions"), list)
        if has_omission_list:
            blocking_omissions = _blocking_items(rt_diff.get("core_argument_omissions"))
            if blocking_omissions:
                reasons.append(f"roundtrip high/medium omissions={len(blocking_omissions)}")
        else:
            omission_count = int(metrics.get("omission_count") or 0)
            if omission_count != 0:
                reasons.append(f"roundtrip omission_count={omission_count}")

        has_distortion_list = isinstance(rt_diff.get("stance_and_logic_distortions"), list)
        if has_distortion_list:
            blocking_distortions = _blocking_items(rt_diff.get("stance_and_logic_distortions"))
            if blocking_distortions:
                reasons.append(f"roundtrip high/medium distortions={len(blocking_distortions)}")
        else:
            distortion_count = int(metrics.get("distortion_count") or 0)
            if distortion_count != 0:
                reasons.append(f"roundtrip distortion_count={distortion_count}")
    return (not reasons, reasons)


def unit_is_verified_non_argument(fid_summary: dict[str, Any], rt_diff: dict[str, Any]) -> bool:
    """Return True iff a 0-node housekeeping/greeting unit is independently confirmed empty by Round-trip."""
    total_nodes = int(fid_summary.get("total_nodes") or 0)
    if total_nodes != 0:
        return False
    if int(fid_summary.get("changed") or 0) != 0 or int(fid_summary.get("added") or 0) != 0:
        return False
    if fid_summary.get("findings"):
        return False
    metrics = rt_diff.get("summary_metrics") if isinstance(rt_diff, dict) else None
    if not isinstance(metrics, dict) or not metrics:
        return False
    if int(metrics.get("core_units_missing") or 0) != 0:
        return False
    if _blocking_items(rt_diff.get("core_argument_omissions")):
        return False
    if _blocking_items(rt_diff.get("stance_and_logic_distortions")):
        return False
    return True


def _contains_any(text: str, cues: tuple[str, ...]) -> bool:
    return any(cue in text for cue in cues)


def series_review_triage(
    series_id: str,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    unit_ids: Optional[list[str]] = None,
    write_report: bool = True,
) -> dict[str, Any]:
    """Aggregate Phase B review outputs into a post-run triage report.

    Separates suspected systemic patterns (both generation-side and reviewer/false-alarm
    patterns recurring across >= 2 units) from one-off model slips, and lists units ready
    for PostgreSQL load vs blocked.
    """
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    units = _unit_dirs(series_dir)
    if not units:
        raise FileNotFoundError(f"No units found under {series_dir / 'units'}; run --phase a first")
    if unit_ids:
        unknown = sorted(set(unit_ids) - {d.name for d in units})
        if unknown:
            raise ValueError(f"unknown units: {unknown}")
        units = [d for d in units if d.name in set(unit_ids)]

    ready_for_db: list[str] = []
    non_argument_units: list[str] = []
    blocked_units: list[dict[str, Any]] = []
    unreviewed_units: list[str] = []
    per_unit: list[dict[str, Any]] = []

    scheduling_units: set[str] = set()
    meta_noise_units: set[str] = set()
    noise_units: set[str] = set()
    fid_verdict_clusters: dict[str, set[str]] = {}
    rt_omission_clusters: dict[str, set[str]] = {}
    rt_distortion_clusters: dict[str, set[str]] = {}
    attribution_cause_clusters: dict[str, set[str]] = {}

    for unit_dir in units:
        uid = unit_dir.name
        fid_path = unit_dir / "fidelity_summary.json"
        rt_path = unit_dir / "roundtrip_diff.json"
        attr_path = unit_dir / "roundtrip_attribution.json"
        if not fid_path.exists() or not rt_path.exists():
            unreviewed_units.append(uid)
            continue

        fid_summary = json.loads(fid_path.read_text(encoding="utf-8"))
        rt_diff = json.loads(rt_path.read_text(encoding="utf-8"))
        rt_attr = json.loads(attr_path.read_text(encoding="utf-8")) if attr_path.exists() else None

        clean, gate_reasons = unit_is_clean(fid_summary, rt_diff)
        non_argument = (not clean) and unit_is_verified_non_argument(fid_summary, rt_diff)
        fid_findings = list(fid_summary.get("findings") or [])
        omissions = list(rt_diff.get("core_argument_omissions") or [])
        distortions = list(rt_diff.get("stance_and_logic_distortions") or [])
        noises = list(rt_diff.get("non_argument_noise") or [])
        blocking_omissions = _blocking_items(omissions)
        blocking_distortions = _blocking_items(distortions)

        for f in fid_findings:
            verdict = str(f.get("verdict") or "unknown")
            kind = str(f.get("kind") or "node")
            fid_verdict_clusters.setdefault(f"{verdict}:{kind}", set()).add(uid)
            blob = json.dumps(f, ensure_ascii=False)
            if _contains_any(blob, _SCHEDULING_CUES):
                scheduling_units.add(uid)

        for om in blocking_omissions:
            cat = str(om.get("category") or "uncategorized")
            rt_omission_clusters.setdefault(cat, set()).add(uid)

        for dist in blocking_distortions:
            cat = str(dist.get("subtype") or dist.get("category") or "uncategorized")
            rt_distortion_clusters.setdefault(cat, set()).add(uid)

        if noises or int((rt_diff.get("summary_metrics") or {}).get("noise_count") or 0) > 0:
            noise_units.add(uid)
        for n in noises:
            blob = json.dumps(n, ensure_ascii=False)
            if _contains_any(blob, _SCHEDULING_CUES):
                scheduling_units.add(uid)
            if _contains_any(blob, _RECONSTRUCTOR_META_CUES):
                meta_noise_units.add(uid)

        attr_causes: list[str] = []
        if isinstance(rt_attr, dict):
            for entry in rt_attr.get("attributions") or rt_attr.get("items") or []:
                if isinstance(entry, dict):
                    cause = str(entry.get("root_cause") or entry.get("primary_blame") or entry.get("blame") or "").strip()
                    if cause:
                        attr_causes.append(cause)
                        attribution_cause_clusters.setdefault(cause, set()).add(uid)

        unit_row = {
            "unit_id": uid,
            "clean": clean,
            "non_argument": non_argument,
            "gate_reasons": [] if non_argument else gate_reasons,
            "fidelity_findings_count": len(fid_findings),
            "rt_high_med_omissions_count": len(blocking_omissions),
            "rt_high_med_distortions_count": len(blocking_distortions),
            "rt_low_omissions_count": len(omissions) - len(blocking_omissions),
            "rt_low_distortions_count": len(distortions) - len(blocking_distortions),
            "rt_noise_count": len(noises) if noises else int((rt_diff.get("summary_metrics") or {}).get("noise_count") or 0),
            "attribution_causes": sorted(set(attr_causes)),
        }
        per_unit.append(unit_row)
        if clean:
            ready_for_db.append(uid)
        elif non_argument:
            non_argument_units.append(uid)
        else:
            blocked_units.append({
                "unit_id": uid,
                "gate_reasons": gate_reasons,
                "fidelity_findings": fid_findings,
                "rt_high_med_omissions": blocking_omissions,
                "rt_high_med_distortions": blocking_distortions,
            })

    suspected_systemic_patterns: list[dict[str, Any]] = []
    systemic_unit_ids: set[str] = set()

    if len(scheduling_units) >= 2:
        suspected_systemic_patterns.append({
            "pattern": "generation_scheduling_as_node",
            "side": "generation",
            "units": sorted(scheduling_units),
            "count": len(scheduling_units),
            "summary": "Classroom scheduling/deferral announcements repeatedly turned into argument/question nodes.",
        })
        systemic_unit_ids.update(scheduling_units)

    if len(meta_noise_units) >= 2:
        suspected_systemic_patterns.append({
            "pattern": "reviewer_reconstructor_meta_noise",
            "side": "reviewer",
            "units": sorted(meta_noise_units),
            "count": len(meta_noise_units),
            "summary": "Stage 1 blind reconstructor leaked graph/edge metadata into narrative prose, causing noise false alarms.",
        })

    if len(noise_units) >= 2 and not meta_noise_units:
        suspected_systemic_patterns.append({
            "pattern": "roundtrip_noise_cluster",
            "side": "reviewer_or_generation",
            "units": sorted(noise_units),
            "count": len(noise_units),
            "summary": "Multiple units flagged non_argument_noise; inspect whether reconstructor or generator introduced noise.",
        })

    for key, matched in sorted(fid_verdict_clusters.items()):
        if len(matched) >= 2:
            suspected_systemic_patterns.append({
                "pattern": f"fidelity_cluster:{key}",
                "side": "generation_or_reviewer",
                "units": sorted(matched),
                "count": len(matched),
                "summary": f"Recurring fidelity finding cluster ({key}) across {len(matched)} units.",
            })
            systemic_unit_ids.update(matched)

    for cat, matched in sorted(rt_omission_clusters.items()):
        if len(matched) >= 2:
            suspected_systemic_patterns.append({
                "pattern": f"rt_omission_cluster:{cat}",
                "side": "generation",
                "units": sorted(matched),
                "count": len(matched),
                "summary": f"Recurring high/medium roundtrip omission ({cat}) across {len(matched)} units.",
            })
            systemic_unit_ids.update(matched)

    for cat, matched in sorted(rt_distortion_clusters.items()):
        if len(matched) >= 2:
            suspected_systemic_patterns.append({
                "pattern": f"rt_distortion_cluster:{cat}",
                "side": "generation_or_reviewer",
                "units": sorted(matched),
                "count": len(matched),
                "summary": f"Recurring high/medium roundtrip distortion ({cat}) across {len(matched)} units.",
            })
            systemic_unit_ids.update(matched)

    for cause, matched in sorted(attribution_cause_clusters.items()):
        if len(matched) >= 2:
            suspected_systemic_patterns.append({
                "pattern": f"attribution_cluster:{cause}",
                "side": "attribution",
                "units": sorted(matched),
                "count": len(matched),
                "summary": f"Recurring roundtrip attribution root cause ({cause}) across {len(matched)} units.",
            })

    # Cross-series ledger red-flag check: compare THIS series's patterns against the
    # entire historical repair ledger so single-series "one-offs" that recur across
    # >= 3 series cannot be silently glossed over.
    cross_series_red_flags: list[dict[str, Any]] = []
    ledger_path = series_dir.parent / "one_off_repair_ledger.jsonl"
    if ledger_path.exists():
        from backend.pipeline import unit_argument_repair as repair_mod

        ledger_summary = repair_mod.summarize_repair_ledger(ledger_path)
        ledger_by_pattern = {
            item["pattern"]: item
            for item in (ledger_summary.get("recurring_cross_series") or [])
        }
        current_pattern_units: dict[str, set[str]] = {}
        for key, matched in fid_verdict_clusters.items():
            current_pattern_units[f"fidelity:{key}"] = set(matched)
        for cat, matched in rt_omission_clusters.items():
            current_pattern_units[f"rt_omission:{cat}"] = set(matched)
        for cat, matched in rt_distortion_clusters.items():
            current_pattern_units[f"rt_distortion:{cat}"] = set(matched)
        for pat, matched in sorted(current_pattern_units.items()):
            # Avoid alert fatigue: require >= 2 units in THIS series plus >= 3 total series
            # across history before escalating a cross-series red flag.
            if len(matched) < 2:
                continue
            hist = ledger_by_pattern.get(pat)
            if not hist:
                continue
            hist_series = set(hist.get("series_ids") or [])
            total_series = len(hist_series | {series_id})
            if total_series >= 3:
                cross_series_red_flags.append({
                    "pattern": pat,
                    "this_series_units": sorted(matched),
                    "historical_series_count": int(hist.get("series_count") or 0),
                    "total_series_including_this": total_series,
                    "historical_occurrences": int(hist.get("total_occurrences") or 0),
                    "summary": (
                        f"RED FLAG: {pat} hit {len(matched)} unit(s) here AND already recurred "
                        f"{hist.get('total_occurrences', 0)} times across {hist.get('series_count', 0)} series."
                    ),
                })
                systemic_unit_ids.update(matched)

    one_off_units = [b["unit_id"] for b in blocked_units if b["unit_id"] not in systemic_unit_ids]

    report = {
        "version": "series_review_triage_v1",
        "series_id": series_id,
        "reviewed_count": len(per_unit),
        "unreviewed_units": unreviewed_units,
        "ready_for_db_count": len(ready_for_db),
        "non_argument_count": len(non_argument_units),
        "blocked_count": len(blocked_units),
        "ready_for_db": ready_for_db,
        "non_argument_units": non_argument_units,
        "blocked_units": blocked_units,
        "suspected_systemic_patterns": suspected_systemic_patterns,
        "cross_series_red_flags": cross_series_red_flags,
        "systemic_action_recommended": bool(suspected_systemic_patterns or cross_series_red_flags),
        "one_off_units": one_off_units,
        "units": per_unit,
    }
    if write_report:
        report_path = series_dir / "review_triage.json"
        payload_bytes = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
        _atomic_artifact_write(report_path, payload_bytes)
        initial_path = series_dir / "review_triage.initial.json"
        if not initial_path.exists():
            _atomic_artifact_write(initial_path, payload_bytes)
        report["report_path"] = str(report_path)
    return report


def _candidate_requires_visual_reviewer(candidate: dict[str, Any]) -> bool:
    """Return True when the unit carries image attachments unsupported by agy/Gemini CLI."""
    if any(
        s.get("input_form") == "original_png"
        for s in (candidate.get("native_slide_sources") or [])
    ):
        return True
    return bool(candidate.get("visual_blocks"))


def _resolve_unit_review_model(review_model: str, candidate: Optional[dict[str, Any]]) -> str:
    """Return the reviewer model for a unit (AgySubscriptionClient now supports PNG via --add-dir)."""
    del candidate
    return review_model


def maybe_auto_enqueue_slides(
    series_id: str,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    approved_by: str = "auto_all_units_loaded",
) -> Optional[dict[str, Any]]:
    """Auto-enqueue Stage 2 PPT generation once all units of a series are verified on disk and loaded in PostgreSQL."""
    try:
        from backend.pipeline import series_slides_automatic as ssa

        cat_entry = _catalog_series_entry(series_id, Path(data_base_dir))
        if cat_entry and cat_entry.get("skip_slides"):
            return {"status": "skipped", "detail": "skip_slides=true in sermon_series.json"}

        # End-to-end pre-check: every unit in segmentation.json must have a readable, non-empty
        # unit-argument.json before handing off to Stage 2 (fail-closed).
        series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
        seg_path = series_dir / "segmentation.json"
        if seg_path.exists():
            seg = json.loads(seg_path.read_text(encoding="utf-8"))
            if seg.get("source_type") == "notes_manuscript" or (series_dir / "notes-source.json").exists():
                return {"status": "skipped", "detail": "notes_manuscript uses reading_deck rather than audio slides"}
            missing_or_corrupt: list[str] = []
            for u in seg.get("units") or []:
                uid = u.get("unit_id")
                if not uid:
                    continue
                arg_path = series_dir / "units" / uid / "unit-argument.json"
                if not arg_path.exists() or arg_path.stat().st_size == 0:
                    missing_or_corrupt.append(uid)
                    continue
                try:
                    parsed = json.loads(arg_path.read_text(encoding="utf-8"))
                    if not isinstance(parsed, dict) or not isinstance(parsed.get("nodes"), dict):
                        missing_or_corrupt.append(uid)
                except Exception:  # noqa: BLE001
                    missing_or_corrupt.append(uid)
            if missing_or_corrupt:
                return {
                    "status": "not_ready",
                    "detail": f"missing or corrupt unit-argument.json: {', '.join(missing_or_corrupt)}",
                }

        status = ssa.series_slides_status(Path(data_base_dir), series_id)
        if status.get("status") != "not_approved":
            return {"status": "already_" + str(status.get("status"))}
        enqueued = ssa.approve_and_enqueue(
            Path(data_base_dir),
            series_id,
            approved_by=approved_by,
            wake_worker=True,
        )
        return {"status": "enqueued", "slides_status": enqueued.get("status")}
    except Exception as exc:  # noqa: BLE001
        if exc.__class__.__name__ == "SeriesNotReadyError":
            return {"status": "not_ready", "detail": str(exc)}
        return {"status": "skipped_error", "detail": str(exc)}


def run_phase_b(
    series_id: str,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    gpt_client: Any = None,
    opus_judge_client: Any = None,
    opus_attr_client: Any = None,
    review_model: str = DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = False,
    workers: int = 1,
    unit_ids: Optional[list[str]] = None,
    auto_load: bool = False,
    db_conn: Any = None,
) -> dict[str, Any]:
    """Run Phase B verification (default Gemini 4 Neon subscription; switchable to Claude Opus or failover).

    Supports parallel unit verification via ``workers`` (each thread gets its own reviewer
    clients so ``call_artifacts`` never races, while DB sync is serialized via a lock).
    When ``auto_load=True``, units that pass both fidelity and round-trip with zero issues are
    automatically synced to PostgreSQL via ``unit_argument_load.sync_unit`` (idempotent, zero duplicates).
    """
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    units = _unit_dirs(series_dir)
    if not units:
        raise FileNotFoundError(f"No units found under {series_dir / 'units'}; run --phase a first")
    if unit_ids:
        unknown = sorted(set(unit_ids) - {d.name for d in units})
        if unknown:
            raise ValueError(f"unknown units: {unknown}")
        units = [d for d in units if d.name in set(unit_ids)]

    def make_review_clients(candidate: Optional[dict[str, Any]] = None) -> tuple[Any, Any]:
        effective_model = _resolve_unit_review_model(review_model, candidate)
        if opus_judge_client is None or opus_attr_client is None:
            default_judge, default_attr = _build_review_clients(effective_model)
            judge = opus_judge_client or default_judge
            attr = opus_attr_client or default_attr
        else:
            judge, attr = opus_judge_client, opus_attr_client
        if wait_on_quota:
            if not isinstance(judge, QuotaWaitingClient):
                judge = QuotaWaitingClient(judge)
            if not isinstance(attr, QuotaWaitingClient):
                attr = QuotaWaitingClient(attr)
        return judge, attr

    owned_conn = None
    conn = db_conn
    if auto_load and conn is None:
        from backend.pipeline import argument_review

        owned_conn = argument_review.connect()
        conn = owned_conn
    db_lock = threading.Lock()

    def process_unit(unit_dir: Path) -> dict[str, Any]:
        unit_arg_path = unit_dir / "unit-argument.json"
        if not unit_arg_path.exists():
            raise FileNotFoundError(f"Missing {unit_arg_path}; run --phase a first")
        candidate = json.loads(unit_arg_path.read_text(encoding="utf-8"))

        unit_judge, unit_attr = make_review_clients(candidate)

        # Step B1: Fidelity judge (only on prefilter needs_look)
        fid_dir = unit_dir / "fidelity"
        fid_summary_path = unit_dir / "fidelity_summary.json"
        if not fid_summary_path.exists():
            if not (fid_dir / "prefilter.json").exists():
                raise FileNotFoundError(f"Missing {fid_dir / 'prefilter.json'}; run --phase a first")
            t0 = time.time()
            final_report = fidelity.run_judge(candidate, fid_dir, unit_judge)
            _write_fidelity_summary(unit_dir, final_report, time.time() - t0)
        fid_summary = json.loads(fid_summary_path.read_text(encoding="utf-8"))

        # Step B2: Round-trip Stage 2 & 3 (reusing Stage 1 when cached)
        rt_diff_path = unit_dir / "roundtrip_diff.json"
        rt_attr_path = unit_dir / "roundtrip_attribution.json"
        if not rt_diff_path.exists():
            rt_dir = unit_dir / "roundtrip"
            gpt = gpt_client or _build_gpt_client()
            roundtrip.run_verification(
                unit_arg_path,
                rt_dir,
                reuse_stage1=True,
                reconstructor_client=gpt,
                judge_client=unit_judge,
                attributor_client=unit_attr,
            )
            shutil.copyfile(rt_dir / "04_structured_diff_report.json", rt_diff_path)
            attr_src = rt_dir / "05_root_cause_attribution.json"
            if attr_src.exists():
                shutil.copyfile(attr_src, rt_attr_path)
        rt_diff = json.loads(rt_diff_path.read_text(encoding="utf-8"))

        clean, gate_reasons = unit_is_clean(fid_summary, rt_diff)
        non_argument = (not clean) and unit_is_verified_non_argument(fid_summary, rt_diff)
        db_sync: Optional[dict[str, Any]] = None
        if auto_load:
            if clean:
                from backend.pipeline import unit_argument_load as loader

                with db_lock:
                    db_sync = loader.sync_unit(
                        conn,
                        unit_dir,
                        series_id=series_id,
                        unit_id=unit_dir.name,
                        data_base_dir=data_base_dir,
                        allow_unapproved=True,
                    )
                    if owned_conn is not None:
                        owned_conn.commit()
            else:
                db_sync = {"status": "skipped", "reasons": gate_reasons}

        return {
            "unit_id": unit_dir.name,
            "fidelity_faithful": fid_summary.get("faithful"),
            "fidelity_total": fid_summary.get("total_nodes"),
            "fidelity_findings": len(fid_summary.get("findings") or []),
            "roundtrip_diff": rt_diff_path.exists(),
            "roundtrip_attribution": rt_attr_path.exists(),
            "clean": clean,
            **({"db_sync": db_sync} if db_sync is not None else {}),
        }

    max_workers = max(1, int(workers))
    try:
        if max_workers == 1 or len(units) <= 1:
            unit_summaries = [process_unit(d) for d in units]
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                unit_summaries = list(pool.map(process_unit, units))
    finally:
        if owned_conn is not None:
            owned_conn.close()

    triage = series_review_triage(
        series_id,
        data_base_dir=data_base_dir,
        unit_ids=unit_ids,
        write_report=unit_ids is None,
    )
    slides_auto_enqueue = (
        maybe_auto_enqueue_slides(series_id, data_base_dir=data_base_dir)
        if auto_load and conn is None
        else None
    )
    return {
        "phase": "b",
        "series_id": series_id,
        "series_dir": str(series_dir),
        "unit_count": len(unit_summaries),
        "units": unit_summaries,
        **({"slides_auto_enqueue": slides_auto_enqueue} if slides_auto_enqueue is not None else {}),
        "triage": {
            "ready_for_db_count": triage["ready_for_db_count"],
            "blocked_count": triage["blocked_count"],
            "systemic_action_recommended": triage["systemic_action_recommended"],
            "suspected_systemic_patterns": triage["suspected_systemic_patterns"],
            "one_off_units": triage["one_off_units"],
            **({"report_path": triage["report_path"]} if "report_path" in triage else {}),
        },
    }


def run_series_pipelined(
    series_id: str,
    *,
    title: Optional[str] = None,
    lecture_paths: Optional[list[Path]] = None,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    gpt_client: Any = None,
    opus_judge_client: Any = None,
    opus_attr_client: Any = None,
    review_model: str = DEFAULT_REVIEW_MODEL,
    wait_on_quota: bool = False,
    skip_roundtrip_stage1: bool = False,
    workers: int = 2,
    phase_b_workers: Optional[int] = None,
    unit_ids: Optional[list[str]] = None,
    auto_load: bool = True,
    db_conn: Any = None,
    independent_lectures: Optional[bool] = None,
) -> dict[str, Any]:
    """Run Phase A and Phase B as a unit-level producer-consumer pipeline.

    As soon as any unit finishes Phase A (GPT+Jev), it is immediately enqueued for
    Phase B (independent reviewer + clean auto-DB-load) without waiting for the rest
    of the series' Phase A units to complete.
    """
    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    b_workers = max(1, int(phase_b_workers if phase_b_workers is not None else workers))
    work_q: queue.Queue[Optional[Path]] = queue.Queue()
    b_summaries: list[dict[str, Any]] = []
    b_errors: list[BaseException] = []
    b_lock = threading.Lock()
    db_lock = threading.Lock()

    owned_conn = None
    conn = db_conn
    if auto_load and conn is None:
        from backend.pipeline import argument_review

        owned_conn = argument_review.connect()
        conn = owned_conn

    def make_review_clients(candidate: Optional[dict[str, Any]] = None) -> tuple[Any, Any]:
        effective_model = _resolve_unit_review_model(review_model, candidate)
        if opus_judge_client is None or opus_attr_client is None:
            default_judge, default_attr = _build_review_clients(effective_model)
            judge = opus_judge_client or default_judge
            attr = opus_attr_client or default_attr
        else:
            judge, attr = opus_judge_client, opus_attr_client
        if wait_on_quota:
            if not isinstance(judge, QuotaWaitingClient):
                judge = QuotaWaitingClient(judge)
            if not isinstance(attr, QuotaWaitingClient):
                attr = QuotaWaitingClient(attr)
        return judge, attr

    def _run_phase_b_unit(unit_dir: Path) -> dict[str, Any]:
        unit_arg_path = unit_dir / "unit-argument.json"
        candidate = json.loads(unit_arg_path.read_text(encoding="utf-8"))
        unit_judge, unit_attr = make_review_clients(candidate)

        fid_dir = unit_dir / "fidelity"
        fid_summary_path = unit_dir / "fidelity_summary.json"
        if not fid_summary_path.exists():
            t0 = time.time()
            final_report = fidelity.run_judge(candidate, fid_dir, unit_judge)
            _write_fidelity_summary(unit_dir, final_report, time.time() - t0)
        fid_summary = json.loads(fid_summary_path.read_text(encoding="utf-8"))

        rt_diff_path = unit_dir / "roundtrip_diff.json"
        rt_attr_path = unit_dir / "roundtrip_attribution.json"
        if not rt_diff_path.exists():
            rt_dir = unit_dir / "roundtrip"
            gpt = gpt_client or _build_gpt_client()
            roundtrip.run_verification(
                unit_arg_path,
                rt_dir,
                reuse_stage1=True,
                reconstructor_client=gpt,
                judge_client=unit_judge,
                attributor_client=unit_attr,
            )
            shutil.copyfile(rt_dir / "04_structured_diff_report.json", rt_diff_path)
            attr_src = rt_dir / "05_root_cause_attribution.json"
            if attr_src.exists():
                shutil.copyfile(attr_src, rt_attr_path)
        rt_diff = json.loads(rt_diff_path.read_text(encoding="utf-8"))

        clean, gate_reasons = unit_is_clean(fid_summary, rt_diff)
        non_argument = (not clean) and unit_is_verified_non_argument(fid_summary, rt_diff)
        db_sync: Optional[dict[str, Any]] = None
        if auto_load:
            if clean:
                from backend.pipeline import unit_argument_load as loader

                with db_lock:
                    db_sync = loader.sync_unit(
                        conn,
                        unit_dir,
                        series_id=series_id,
                        unit_id=unit_dir.name,
                        data_base_dir=data_base_dir,
                        allow_unapproved=True,
                    )
                    if owned_conn is not None:
                        owned_conn.commit()
            else:
                db_sync = {"status": "skipped", "reasons": gate_reasons}

        return {
            "unit_id": unit_dir.name,
            "fidelity_faithful": fid_summary.get("faithful"),
            "fidelity_total": fid_summary.get("total_nodes"),
            "fidelity_findings": len(fid_summary.get("findings") or []),
            "roundtrip_diff": rt_diff_path.exists(),
            "roundtrip_attribution": rt_attr_path.exists(),
            "clean": clean,
            **({"db_sync": db_sync} if db_sync is not None else {}),
        }

    def _consumer() -> None:
        while True:
            unit_dir = work_q.get()
            if unit_dir is None:
                work_q.task_done()
                return
            try:
                summary = _run_phase_b_unit(unit_dir)
                with b_lock:
                    b_summaries.append(summary)
            except BaseException as exc:  # noqa: BLE001
                with b_lock:
                    b_errors.append(exc)
            finally:
                work_q.task_done()

    threads = [threading.Thread(target=_consumer, daemon=True) for _ in range(b_workers)]
    for t in threads:
        t.start()

    try:
        phase_a_out = run_phase_a(
            series_id,
            title=title,
            lecture_paths=lecture_paths,
            data_base_dir=data_base_dir,
            gpt_client=gpt_client,
            skip_roundtrip_stage1=skip_roundtrip_stage1,
            workers=workers,
            unit_ids=unit_ids,
            independent_lectures=independent_lectures,
            on_unit_complete=work_q.put,
        )
    finally:
        for _ in threads:
            work_q.put(None)
        for t in threads:
            t.join()
        if owned_conn is not None:
            owned_conn.close()

    if b_errors:
        raise b_errors[0]

    b_summaries.sort(key=lambda r: r["unit_id"])
    triage = series_review_triage(
        series_id,
        data_base_dir=data_base_dir,
        unit_ids=unit_ids,
        write_report=unit_ids is None,
    )
    slides_auto_enqueue = (
        maybe_auto_enqueue_slides(series_id, data_base_dir=data_base_dir)
        if auto_load and conn is None
        else None
    )
    phase_b_out = {
        "phase": "b",
        "series_id": series_id,
        "series_dir": str(series_dir),
        "unit_count": len(b_summaries),
        "units": b_summaries,
        **({"slides_auto_enqueue": slides_auto_enqueue} if slides_auto_enqueue is not None else {}),
        "triage": {
            "ready_for_db_count": triage["ready_for_db_count"],
            "blocked_count": triage["blocked_count"],
            "systemic_action_recommended": triage["systemic_action_recommended"],
            "suspected_systemic_patterns": triage["suspected_systemic_patterns"],
            "one_off_units": triage["one_off_units"],
            **({"report_path": triage["report_path"]} if "report_path" in triage else {}),
        },
    }
    return {
        "phase": "all",
        "pipelined": True,
        "series_id": series_id,
        "series_dir": str(series_dir),
        "phase_a": phase_a_out,
        "phase_b": phase_b_out,
    }


def _prune_wrong_theme_edges(theme_dir: Path) -> dict[str, Any]:
    """Remove edges judged ``wrong`` by ``series-verify.json`` and log them in ``edits.json``."""
    arg_path = theme_dir / "series-argument.json"
    verify_path = theme_dir / "series-verify.json"
    if not arg_path.exists() or not verify_path.exists():
        return {"pruned_count": 0}
    verify = json.loads(verify_path.read_text(encoding="utf-8"))
    wrong_ids = {
        str(row.get("edge_id") or "")
        for row in (verify.get("all") or [])
        if str(((row.get("final") or {}).get("verdict") or "")).strip().lower() == "wrong"
    }
    if not wrong_ids:
        return {"pruned_count": 0}

    before_bytes = arg_path.read_bytes()
    before_sha = hashlib.sha256(before_bytes).hexdigest()
    data = json.loads(before_bytes.decode("utf-8"))
    edges = list(data.get("edges") or [])
    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for idx, edge in enumerate(edges, 1):
        eid = f"E{idx:02d}"
        if eid in wrong_ids:
            removed.append(edge)
        else:
            kept.append(edge)
    if not removed:
        return {"pruned_count": 0}

    data["edges"] = kept
    after_bytes = (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    _atomic_artifact_write(arg_path, after_bytes)
    after_sha = hashlib.sha256(arg_path.read_bytes()).hexdigest()

    edits_path = theme_dir / "edits.json"
    history = json.loads(edits_path.read_text(encoding="utf-8")) if edits_path.exists() else []
    history.append({
        "removed": removed,
        "reason": "series_argument_verify 判 wrong；依負責人 2026-12-09 規則自動剔除，Claim 留在各自單元",
        "series_argument_sha256_before": before_sha,
        "series_argument_sha256_after": after_sha,
    })
    _atomic_artifact_write(edits_path, (json.dumps(history, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
    return {
        "pruned_count": len(removed),
        "before_sha256": before_sha,
        "after_sha256": after_sha,
    }


def run_series_themes(
    series_id: str,
    *,
    data_base_dir: Path = DEFAULT_DATA_BASE_DIR,
    review_model: str = DEFAULT_REVIEW_MODEL,
    auto_load: bool = True,
) -> dict[str, Any]:
    """Run series-level cross-unit theme discovery, theme argument, verification, wrong-edge pruning, and DB load."""
    import subprocess
    import sys
    from backend.pipeline import argument_review, series_argument, series_argument_load, series_theme

    series_dir = Path(data_base_dir) / "unit_argument_series" / series_id
    seg_path = series_dir / "segmentation.json"
    if not seg_path.exists():
        raise FileNotFoundError(f"Missing {seg_path}")
    seg = json.loads(seg_path.read_text(encoding="utf-8"))
    current_unit_shas = {
        u["unit_id"]: hashlib.sha256((series_dir / "units" / u["unit_id"] / "unit-argument.json").read_bytes()).hexdigest()
        for u in (seg.get("units") or [])
        if (series_dir / "units" / u["unit_id"] / "unit-argument.json").exists()
    }
    themes_root = series_dir / "themes"
    themes_path = themes_root / "themes.json"

    gpt = None

    def get_gpt() -> Any:
        nonlocal gpt
        if gpt is None:
            gpt = _build_gpt_client()
        return gpt

    need_themes = True
    if themes_path.exists():
        existing_themes = json.loads(themes_path.read_text(encoding="utf-8"))
        if existing_themes.get("unit_sha256") == current_unit_shas:
            need_themes = False

    if need_themes:
        ports = artifacts.Models(get_gpt(), themes_root)
        series_theme.run(series_dir, themes_root, ports)

    themes_doc = json.loads(themes_path.read_text(encoding="utf-8"))
    theme_results: list[dict[str, Any]] = []

    def _run_verify(tdir: Path) -> dict[str, Any]:
        cmd = [
            sys.executable,
            "-m",
            "backend.pipeline.series_argument_verify",
            "--series-argument",
            str(tdir / "series-argument.json"),
            "--out",
            str(tdir),
            "--review-model",
            review_model,
        ]
        subprocess.check_output(cmd, text=True)
        return json.loads((tdir / "series-verify.json").read_text(encoding="utf-8"))

    for t in themes_doc.get("themes") or []:
        tid = t["id"]
        tdir = themes_root / tid
        arg_path = tdir / "series-argument.json"
        verify_path = tdir / "series-verify.json"

        member_units = [m["unit"] for m in (t.get("members") or [])]
        member_unit_shas = {u: current_unit_shas[u] for u in member_units if u in current_unit_shas}
        need_arg = True
        if arg_path.exists():
            existing_arg = json.loads(arg_path.read_text(encoding="utf-8"))
            if existing_arg.get("unit_sha256") == member_unit_shas:
                need_arg = False
        if need_arg:
            t_ports = artifacts.Models(get_gpt(), tdir)
            series_argument.run_theme(series_dir, tid, tdir, t_ports)

        arg_sha = hashlib.sha256(arg_path.read_bytes()).hexdigest()
        need_verify = True
        if verify_path.exists():
            existing_verify = json.loads(verify_path.read_text(encoding="utf-8"))
            v_sha = existing_verify.get("series_argument_sha256_after") or existing_verify.get("series_argument_sha256")
            if v_sha == arg_sha:
                need_verify = False
        verify_doc = _run_verify(tdir) if need_verify else json.loads(verify_path.read_text(encoding="utf-8"))

        pruned = _prune_wrong_theme_edges(tdir)
        if pruned.get("pruned_count", 0) > 0:
            # Re-verify with 100% cached verdict reuse (0 extra LLM calls) so series-verify.json binds cleanly
            verify_doc = _run_verify(tdir)

        load_info: Optional[dict[str, Any]] = None
        if auto_load:
            arg_sha_final = hashlib.sha256(arg_path.read_bytes()).hexdigest()
            try:
                with argument_review.connect() as conn:
                    store = series_argument_load.Store(conn)
                    holder = store.series_holder(series_id, tid)
                    if holder and holder.endswith("-" + arg_sha_final[:12]):
                        load_info = {"status": "unchanged", "change_set_id": holder}
                    else:
                        loaded = series_argument_load.load_series(
                            conn,
                            tdir,
                            series_id=series_id,
                            replaces=holder,
                            theme=tid,
                        )
                        load_info = {"status": "loaded", **loaded}
            except Exception as exc:  # noqa: BLE001
                load_info = {"status": "load_error", "error": str(exc)}

        theme_results.append({
            "theme_id": tid,
            "question": (t.get("question") or {}).get("statement", ""),
            "units": [m["unit"] for m in (t.get("members") or [])],
            "edges": verify_doc.get("edges"),
            "holds": verify_doc.get("holds"),
            "weak": verify_doc.get("weak"),
            "wrong": verify_doc.get("wrong"),
            "pruned_wrong_edges": pruned.get("pruned_count", 0),
            **({"db_load": load_info} if load_info is not None else {}),
        })

    return {
        "phase": "themes",
        "series_id": series_id,
        "theme_count": len(theme_results),
        "units_without_theme": list(themes_doc.get("units_without_theme") or []),
        "themes": theme_results,
    }


def clean_incomplete_call_dirs(series_dir: Path) -> list[str]:
    """Remove interrupted/failed call cache dirs so an explicit rerun can recover cleanly.

    Never invoked silently; callers must opt in (e.g. --clean-incomplete-calls) so the
    fail-closed subscription receipt invariant remains intact for normal runs.
    """
    series_dir = Path(series_dir)
    if not series_dir.exists():
        return []
    removed: list[str] = []
    # Only scan Stage 1 argument-pipeline subtrees; never touch Stage 2 (slides-orchestrator/).
    scan_roots = [p for p in (series_dir / "units", series_dir / "themes", series_dir / ".seg_cache") if p.exists()]
    # 1) Subscription CLI invocations missing exit.json or with non-zero returncode.
    for scan_root in scan_roots:
        for inv in sorted(scan_root.rglob("invocation.json")):
            if not inv.exists():
                continue
            inv_dir = inv.parent
            receipt = inv_dir / "exit.json"
            failed = not receipt.exists()
            if not failed:
                try:
                    failed = json.loads(receipt.read_text(encoding="utf-8")).get("returncode") != 0
                except Exception:
                    failed = True
            if not failed:
                continue
            target = inv_dir
            if inv_dir.name == "transport":
                parent = inv_dir.parent
                if (parent / "request.json").exists() and not (parent / "response.json").exists():
                    target = parent
                elif len(parent.name) == 64 and all(c in "0123456789abcdef" for c in parent.name):
                    target = parent
            if target.exists():
                shutil.rmtree(target)
                removed.append(str(target.relative_to(series_dir)))
    # 2) Direct API call dirs with request.json but no response.json.
    for scan_root in scan_roots:
        for req in sorted(scan_root.rglob("request.json")):
            if not req.exists():
                continue
            req_dir = req.parent
            if (req_dir / "response.json").exists():
                continue
            is_call_dir = (
                req_dir.parent.name in {"calls", "gpt", "claude", "gemini"}
                or (len(req_dir.name) == 64 and all(c in "0123456789abcdef" for c in req_dir.name))
            )
            if is_call_dir and req_dir.exists():
                shutil.rmtree(req_dir)
                removed.append(str(req_dir.relative_to(series_dir)))
    return sorted(set(removed))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Two-phase series unit segmentation & argument pipeline")
    parser.add_argument("--series", required=True, help="Series ID, e.g. 2016-nysc-matthew-5")
    parser.add_argument("--title", default=None, help="Optional display title for the series")
    parser.add_argument("--lectures", nargs="*", type=Path, default=None, help="Optional lecture filenames identifying API items (contents are not read)")
    parser.add_argument("--phase", choices=["segment", "a", "b", "all", "recheck", "triage", "repair", "themes"], default="a", help="Pipeline phase to run")
    parser.add_argument("--data-base-dir", type=Path, default=DEFAULT_DATA_BASE_DIR)
    parser.add_argument("--skip-roundtrip-stage1", action="store_true", help="Skip Stage 1 blind reconstruction in Phase A")
    parser.add_argument("--offline-dir", type=Path, help="Store segmentation and API packages for an offline unit trial")
    parser.add_argument("--include-unconfirmed", action="store_true", help="Include preview slides in offline segmentation sources")
    parser.add_argument("--workers", type=int, default=1, help="Parallel unit workers for Phase A and Phase B")
    parser.add_argument("--units", nargs="*", default=None, help="Run Phase A/B for only these units, e.g. U07")
    parser.add_argument("--wait-on-quota", action="store_true", help="Sleep until quota reset and retry transient errors in Phase B")
    parser.add_argument("--review-model", default=DEFAULT_REVIEW_MODEL,
                        help="Subscription reviewer for Phase B / recheck (gemini-4-neon-high, claude-opus-5-5, or failover)")
    parser.add_argument("--load", action="store_true", help="Explicitly sync units into PostgreSQL after pipeline completes")
    parser.add_argument("--no-load", action="store_true", help="Disable automatic PostgreSQL write-back for clean units in Phase B")
    parser.add_argument("--clean-incomplete-calls", action="store_true",
                        help="Explicitly remove interrupted/failed call cache dirs under this series before running")
    args = parser.parse_args(argv)

    out: dict[str, Any] = {"series_id": args.series, "phase": args.phase}
    if args.clean_incomplete_calls:
        series_dir = Path(args.data_base_dir) / "unit_argument_series" / args.series
        out["cleaned_incomplete_calls"] = clean_incomplete_call_dirs(series_dir)
    if args.phase == "triage":
        out["triage"] = series_review_triage(
            args.series,
            data_base_dir=args.data_base_dir,
            unit_ids=args.units,
            write_report=args.units is None,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.phase == "repair":
        from backend.pipeline import unit_argument_repair as repair_mod

        out["repair"] = repair_mod.repair_series_blocked(
            args.series,
            data_base_dir=args.data_base_dir,
            unit_ids=args.units,
            review_model=args.review_model,
            auto_load=not args.no_load,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.phase == "themes":
        out["themes"] = run_series_themes(
            args.series,
            data_base_dir=args.data_base_dir,
            review_model=args.review_model,
            auto_load=not args.no_load,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.phase == "recheck":
        if not args.units:
            parser.error("--phase recheck needs --units")
        out["recheck"] = recheck_fidelity(args.series, args.units, data_base_dir=args.data_base_dir,
                                          review_model=args.review_model, wait_on_quota=args.wait_on_quota)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.phase != "segment" and (args.offline_dir or args.include_unconfirmed):
        parser.error("--offline-dir and --include-unconfirmed apply to --phase segment")
    if args.phase == "segment":
        if args.load:
            parser.error("segmentation only produces unit manifests")
        manifests = prepare_series_units(args.series, data_base_dir=args.data_base_dir, title=args.title,
                                         lecture_paths=args.lectures, offline_dir=args.offline_dir,
                                         include_unconfirmed=args.include_unconfirmed)
        out["manifests"] = {unit_id: str(path) for unit_id, path in manifests.items()}
    if args.phase == "all":
        pipelined = run_series_pipelined(
            args.series,
            title=args.title,
            lecture_paths=args.lectures,
            data_base_dir=args.data_base_dir,
            skip_roundtrip_stage1=args.skip_roundtrip_stage1,
            workers=args.workers,
            unit_ids=args.units,
            review_model=args.review_model,
            wait_on_quota=args.wait_on_quota,
            auto_load=not args.no_load,
        )
        out["pipelined"] = True
        out["phase_a"] = pipelined["phase_a"]
        out["phase_b"] = pipelined["phase_b"]
    elif args.phase == "a":
        out["phase_a"] = run_phase_a(
            args.series,
            title=args.title,
            lecture_paths=args.lectures,
            data_base_dir=args.data_base_dir,
            skip_roundtrip_stage1=args.skip_roundtrip_stage1,
            workers=args.workers,
            unit_ids=args.units,
        )
    elif args.phase == "b":
        out["phase_b"] = run_phase_b(
            args.series,
            data_base_dir=args.data_base_dir,
            review_model=args.review_model,
            wait_on_quota=args.wait_on_quota,
            workers=args.workers,
            unit_ids=args.units,
            auto_load=not args.no_load,
        )
    if args.load and args.phase not in {"b", "all"}:
        from backend.pipeline import argument_review
        from backend.pipeline import unit_argument_load as loader

        with argument_review.connect() as conn:
            out["load"] = loader.load_series(
                conn, args.series, data_base_dir=args.data_base_dir, allow_unapproved=True, unit_ids=args.units
            )
            conn.commit()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
