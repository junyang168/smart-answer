"""Series-level orchestrator for unit listening slides (plan, run, stage, report).

Reuses existing per-unit slide components without duplicating writing, review, or
preview logic:
  - ``chapter_series_slide_input.compile_unit``
  - ``chapter_subunit_slides.run`` (with at most ONE ``revise_from`` ONLY when all
    blocking review findings are ``severity == "minor"``)
  - ``chapter_slide_eval.semantic_eval_problems`` / ``semantic_eval_findings``
  - ``chapter_series_slide_preview.stage`` (all-or-nothing per unit)

Defaults to dry-run planning (zero model calls). Generation requires ``--run``.
Supports bounded multi-unit parallelism (``--workers 1..3``; cross-lecture
recordings within a single unit stay sequential).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import shutil
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any

from backend.api.config import DATA_BASE_PATH
from backend.pipeline import chapter_exposition
from backend.pipeline import chapter_series_slide_input as slide_input
from backend.pipeline import chapter_series_slide_preview as slide_preview
from backend.pipeline import chapter_slide_eval as slide_eval
from backend.pipeline import chapter_subunit_slides as subunit_slides
from backend.pipeline import failover_judge_client as failover
from backend.pipeline.chapter_material import CHAPTERS, matthew_chapter_slug

MAX_WORKERS = 3
STATE_VERSION = "series_unit_slides_state_v1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _book_chapter_slug(book: str, chapter_num: int) -> str:
    """Resolve `<book>-<chapter>-1-<last_verse>` for any Bible book (not just Matthew)."""
    book_lower = book.lower()
    if book_lower == "mat":
        return matthew_chapter_slug(chapter_num)
    prefix = f"{book_lower}-{chapter_num}-"
    for key in CHAPTERS:
        if key.startswith(prefix):
            return key
    from backend.bible_study.cuv import chapter as cuv_chapter

    verses = cuv_chapter(book_lower.upper(), chapter_num)
    if verses:
        last_verse = max(int(v) for v in verses if str(v).isdigit())
        return f"{book_lower}-{chapter_num}-1-{last_verse}"
    raise ValueError(f"Unknown chapter {book_lower} {chapter_num}")


_BOOK_TITLE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("mat", r"馬太福音|马太福音|馬太|马太"),
    ("mrk", r"馬可福音|马可福音"),
    ("luk", r"路加福音"),
    ("jhn", r"約翰福音|约翰福音"),
    ("act", r"使徒行傳|使徒行传"),
    ("rom", r"羅馬書|罗马书"),
    ("1co", r"哥林多前書|哥林多前书"),
    ("2co", r"哥林多後書|哥林多后书"),
    ("gal", r"加拉太書|加拉太书"),
    ("eph", r"以弗所書|以弗所书"),
    ("php", r"腓立比書|腓立比书"),
    ("col", r"歌羅西書|歌罗西书"),
    ("1ti", r"提摩太前書|提摩太前书"),
    ("2ti", r"提摩太後書|提摩太后书"),
    ("heb", r"希伯來書|希伯来书"),
    ("jas", r"雅各書|雅各书"),
    ("1pe", r"彼得前書|彼得前书"),
    ("2pe", r"彼得後書|彼得后书"),
    ("1jn", r"約翰一書|约翰一书"),
    ("rev", r"啟示錄|启示录"),
)


def _detect_series_book(series_title: str, units: list[dict[str, Any]]) -> str | None:
    for code, pat in _BOOK_TITLE_PATTERNS:
        if re.search(pat, series_title or ""):
            return code
    from backend.api.scripture import reference_slugs
    from collections import Counter

    counts: Counter[str] = Counter()
    for u in units:
        normalized = slide_input._normalize_passage_numerals(str(u.get("passage") or ""))
        for slug in reference_slugs(normalized) or []:
            counts[slug.split("-")[0].lower()] += 1
    if not counts:
        return None
    top_book, top_n = counts.most_common(1)[0]
    return top_book if top_n >= max(2, len(units) // 3) else None


def _chapter_for_passage(passage_text: str, *, preferred_book: str | None = None) -> str:
    """Resolve default chapter slug from a unit's Chinese passage string (any Bible book)."""
    from backend.api.scripture import reference_slugs

    normalized = slide_input._normalize_passage_numerals(re.sub(r"[（(][^）)]*[）)]", "", passage_text))
    clauses = [c.strip() for c in re.split(r"[；;]", normalized) if c.strip()]
    # Ignore trailing cross-reference clauses explicitly marked as 旁證/旁证.
    primary_clauses = [clauses[0]] + [c for c in clauses[1:] if "旁證" not in c and "旁证" not in c] if clauses else []
    target_text = "；".join(primary_clauses)
    parts = [p.strip() for p in re.split(r"[；;、,，]", target_text) if p.strip()]

    def _part_slugs(part: str) -> list[str]:
        slugs = reference_slugs(part) or []
        if not slugs and re.search(r"\d+$", part):
            slugs = reference_slugs(f"{part}:1") or []
        return slugs

    if preferred_book:
        pref = preferred_book.lower()
        for part in parts:
            for slug in _part_slugs(part):
                book, chap = slug.split("-")[:2]
                if book.lower() == pref and chap.isdigit():
                    return _book_chapter_slug(book, int(chap))
        if pref == "mat":
            match = re.search(r"(?:馬太福音|馬太|太)\s*(\d+)", target_text)
            if match:
                return matthew_chapter_slug(int(match.group(1)))
        raise ValueError(f"Cannot resolve {pref} chapter from passage: {passage_text!r}")

    for part in parts:
        for slug in _part_slugs(part):
            if slug.startswith("mat-"):
                return matthew_chapter_slug(int(slug.split("-")[1]))
    match = re.search(r"(?:馬太福音|馬太|太)\s*(\d+)", target_text)
    if match:
        return matthew_chapter_slug(int(match.group(1)))
    for part in parts:
        for slug in _part_slugs(part):
            book, chap = slug.split("-")[:2]
            if chap.isdigit():
                return _book_chapter_slug(book, int(chap))
    raise ValueError(f"Cannot resolve chapter from passage: {passage_text!r}")


def _infer_unit_chapters(units: list[dict[str, Any]], *, series_title: str = "") -> list[str | None]:
    """Infer a chapter slug per unit, preferring the series' own book and inheriting from neighbors."""
    preferred_book = _detect_series_book(series_title, units)
    resolved: list[str | None] = []
    for u in units:
        passage_text = str(u.get("passage") or "")
        ch: str | None = None
        try:
            ch = _chapter_for_passage(passage_text, preferred_book=preferred_book)
        except ValueError:
            ch = None
        if ch is None and preferred_book:
            # Explicit cross-book unit in a topical/multi-book series (e.g. Ruxin 2013秋 U01
            # expounding 歌羅西書1:15–20 in a series whose preferred_book is jhn) must keep its
            # own book/chapter instead of inheriting an unrelated neighbor's chapter.
            try:
                ch = _chapter_for_passage(passage_text)
            except ValueError:
                ch = None
        resolved.append(ch)
    last: str | None = None
    for idx, ch in enumerate(resolved):
        if ch is not None:
            last = ch
        elif last is not None:
            resolved[idx] = last
    nxt: str | None = None
    for idx in range(len(resolved) - 1, -1, -1):
        if resolved[idx] is not None:
            nxt = resolved[idx]
        elif nxt is not None:
            resolved[idx] = nxt
    return resolved


def _slug_recording(source_id: str, index: int) -> str:
    m = re.search(r"(\d+)\s*$", source_id.strip())
    return f"rec-{int(m.group(1)):02d}" if m else f"rec-{index:02d}"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=".state-", delete=False) as tmp:
        tmp.write(json.dumps(payload, ensure_ascii=False, indent=2))
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, path)


def _load_state(path: Path, series_id: str) -> dict[str, Any]:
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("series") == series_id:
            return data
    return {
        "schema_version": STATE_VERSION,
        "series": series_id,
        "updated_at": _now_iso(),
        "units": {},
    }


def _find_slides_and_selection(run_dir: Path, passage: str) -> tuple[Path | None, Path | None]:
    slides_dir = run_dir / "data" / "chapter_slides" / passage
    if not slides_dir.is_dir():
        return None, None
    slides_path = next((p for p in sorted(slides_dir.glob("*.json")) if p.name.count(".") == 1), None)
    if slides_path is None:
        return None, None
    selection_path = run_dir / "data" / "chapter_exposition" / passage / slides_path.name
    if not selection_path.is_file():
        return slides_path, None
    return slides_path, selection_path


def inspect_run_dir(
    run_dir: Path,
    passage: str,
    expected_unit_arg_sha: str,
    expected_decisions_sha: str,
) -> dict[str, Any]:
    """Inspect a candidate run directory without calling any model.

    Returns dict with ``status`` in ``{'passed', 'stale_argument', 'invalid'}``,
    plus receipt hash and findings when present.
    """
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        return {"status": "invalid", "reason": "run directory does not exist"}
    slides_path, selection_path = _find_slides_and_selection(run_dir, passage)
    receipt_path = run_dir / "round1.semantic-eval.json"
    if not slides_path or not selection_path or not receipt_path.is_file():
        return {"status": "invalid", "reason": "missing slides, selection, or semantic eval receipt"}

    problems = slide_eval.semantic_eval_problems(
        slides_path, selection_path, receipt_path, allow_published_policy=True
    )
    if problems:
        findings = slide_eval.semantic_eval_findings(
            slides_path, selection_path, receipt_path, allow_published_policy=True
        )
        return {
            "status": "invalid",
            "reason": "semantic eval did not pass",
            "problems": problems,
            "findings": findings,
        }

    ctx_path = run_dir / "claims-context.json"
    stored_arg_sha = None
    stored_dec_sha = None
    if ctx_path.is_file():
        ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
        stored_arg_sha = ctx.get("unit_argument_sha256")
        stored_dec_sha = ctx.get("decisions_sha256")

    if stored_arg_sha and stored_arg_sha != expected_unit_arg_sha:
        return {
            "status": "stale_argument",
            "reason": f"unit_argument_sha256 changed ({stored_arg_sha[:12]} -> {expected_unit_arg_sha[:12]})",
            "previous_run_dir": str(run_dir),
        }
    if stored_dec_sha and stored_dec_sha != expected_decisions_sha:
        return {
            "status": "stale_argument",
            "reason": f"decisions_sha256 changed ({stored_dec_sha[:12]} -> {expected_decisions_sha[:12]})",
            "previous_run_dir": str(run_dir),
        }

    return {
        "status": "passed",
        "run_dir": str(run_dir),
        "receipt_sha256": chapter_exposition.file_sha256(receipt_path),
        "slides_sha256": chapter_exposition.file_sha256(slides_path),
        "selection_sha256": chapter_exposition.file_sha256(selection_path),
    }


def _verify_db_argument_sha(series_id: str, unit_id: str, local_sha: str) -> None:
    """Fail closed if PostgreSQL holds a different unit_argument_sha256 for this unit."""
    from backend.pipeline import argument_review

    unit_key = f"{series_id}/{unit_id}"
    with argument_review.connect() as conn:
        row = conn.execute(
            """
            SELECT change_set_id, metadata->>'unit_argument_sha256'
              FROM wang_knowledge.change_sets
             WHERE status = 'applied'
               AND metadata->>'unit_key' = %s
               AND NOT EXISTS (
                   SELECT 1 FROM wang_knowledge.change_sets r
                    WHERE r.status = 'applied'
                      AND r.metadata->>'replaces' = wang_knowledge.change_sets.change_set_id
               )
             ORDER BY applied_at DESC
             LIMIT 1
            """,
            (unit_key,),
        ).fetchone()
    if not row:
        raise ValueError(f"DB has no active change_set for {unit_key}; load unit before running with --check-db")
    db_cs, db_sha = row[0], row[1]
    if db_sha and db_sha != local_sha:
        raise ValueError(
            f"Argument layer drift for {unit_key}: local unit-argument.json sha={local_sha[:12]} "
            f"!= DB active change_set {db_cs} sha={db_sha[:12]}"
        )


def plan_series(
    config: dict[str, Any],
    *,
    run_root: Path | None = None,
    check_db: bool = False,
    unit_mode: bool | None = None,
) -> dict[str, Any]:
    """Plan every unit (or unit recording in legacy mode) in the series without making any model calls."""
    series_id = str(config["series"])
    series_dir = Path(config["series_dir"]).resolve()
    out_root = Path(run_root or config.get("run_dir") or (series_dir / "slides-orchestrator")).resolve()
    use_unit_mode = bool(config.get("unit_mode")) if unit_mode is None else bool(unit_mode)
    state = _load_state(out_root / "state.json", series_id)
    unit_overrides: dict[str, dict[str, Any]] = config.get("units") or {}
    only_units = set(config.get("only_units") or [])
    existing_runs: dict[str, list[str]] = config.get("existing_runs") or {}

    seg_data = json.loads((series_dir / "segmentation.json").read_text(encoding="utf-8"))
    from backend.pipeline.series_unit_reader import _non_argument_unit_ids

    non_arg_ids = _non_argument_unit_ids(series_dir)
    inferred_chapters = _infer_unit_chapters(seg_data["units"], series_title=series_id)
    planned_units: list[dict[str, Any]] = []
    skip_count = 0
    run_count = 0
    stale_count = 0

    for u, inferred_chapter in zip(seg_data["units"], inferred_chapters, strict=True):
        uid = u["unit_id"]
        if uid in non_arg_ids:
            continue
        if only_units and uid not in only_units:
            continue
        override = unit_overrides.get(uid) or {}
        saved_unit_state = (state.get("units") or {}).get(uid) or {}
        saved_recs = saved_unit_state.get("recordings") or {}
        saved_passed_chapter = (
            str(saved_unit_state.get("as_chapter") or "")
            if saved_recs and all((r or {}).get("status") == "passed" for r in saved_recs.values())
            else ""
        )
        if override.get("chapter"):
            as_chapter = str(override["chapter"])
            passage = str(override.get("run_passage") or as_chapter)
        elif saved_passed_chapter:
            as_chapter = saved_passed_chapter
            passage = str(override.get("run_passage") or saved_unit_state.get("passage") or saved_passed_chapter)
        elif inferred_chapter:
            as_chapter = inferred_chapter
            passage = str(override.get("run_passage") or inferred_chapter)
        else:
            raise ValueError(f"Cannot resolve chapter for {series_id}/{uid} from passage: {u.get('passage')!r}")

        unit_arg_path = series_dir / "units" / uid / "unit-argument.json"
        if not unit_arg_path.is_file():
            raise FileNotFoundError(f"Missing unit-argument.json for {series_id}/{uid}: {unit_arg_path}")
        unit_arg_bytes = unit_arg_path.read_bytes()
        unit_arg_sha = hashlib.sha256(unit_arg_bytes).hexdigest()
        if check_db:
            _verify_db_argument_sha(series_id, uid, unit_arg_sha)

        argument = json.loads(unit_arg_bytes)
        source_ids = [str(s["source_id"]) for s in argument["sources"]]
        saved_unit_state = (state.get("units") or {}).get(uid) or {}
        saved_recs = saved_unit_state.get("recordings") or {}
        hinted_dirs = existing_runs.get(uid) or []

        rec_plans: list[dict[str, Any]] = []
        if use_unit_mode:
            selection, context = slide_input.compile_unit(series_dir, uid, passage, unit_mode=True)
            candidate_dirs: list[Path] = []
            if hinted_dirs:
                candidate_dirs.append(Path(hinted_dirs[0]))
            prev_rec = saved_recs.get("__unit__") or {}
            if prev_rec.get("run_dir"):
                candidate_dirs.append(Path(prev_rec["run_dir"]))
            unit_dir = out_root / uid
            if unit_dir.is_dir():
                attempt_dirs = sorted(
                    (p for p in unit_dir.glob("attempt-*") if p.is_dir()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                candidate_dirs.extend(attempt_dirs)
            candidate_dirs.extend([unit_dir / "attempt-3", unit_dir / "attempt-2", unit_dir / "attempt-1"])

            status = "pending"
            matched: dict[str, Any] = {}
            stale_reason = None
            seen_cands: set[str] = set()
            for cand in candidate_dirs:
                key = str(cand)
                if key in seen_cands:
                    continue
                seen_cands.add(key)
                verdict = inspect_run_dir(
                    cand, passage, context["unit_argument_sha256"], context["decisions_sha256"]
                )
                if verdict["status"] == "passed":
                    status = "passed"
                    matched = verdict
                    break
                if verdict["status"] == "stale_argument" and stale_reason is None:
                    status = "stale_argument"
                    stale_reason = verdict["reason"]

            if status == "passed":
                skip_count += 1
            else:
                run_count += 1
                if status == "stale_argument":
                    stale_count += 1

            rec_plans.append({
                "unit_id": uid,
                "source_id": "__unit__",
                "rec_tag": "",
                "passage": passage,
                "as_chapter": as_chapter,
                "unit_argument_sha256": context["unit_argument_sha256"],
                "decisions_sha256": context["decisions_sha256"],
                "status": status,
                "stale_reason": stale_reason,
                "passed_run_dir": matched.get("run_dir"),
                "receipt_sha256": matched.get("receipt_sha256"),
                "selection": selection,
                "context": context,
            })
        else:
            for idx, source_id in enumerate(source_ids, start=1):
                selection, context = slide_input.compile_unit(series_dir, uid, passage, source_id=source_id)
                rec_tag = _slug_recording(source_id, idx)

                candidate_dirs = []
                if idx - 1 < len(hinted_dirs):
                    candidate_dirs.append(Path(hinted_dirs[idx - 1]))
                prev_rec = saved_recs.get(source_id) or {}
                if prev_rec.get("run_dir"):
                    candidate_dirs.append(Path(prev_rec["run_dir"]))
                default_attempt_2 = out_root / uid / rec_tag / "attempt-2-revise"
                default_attempt_1 = out_root / uid / rec_tag / "attempt-1"
                candidate_dirs.extend([default_attempt_2, default_attempt_1])

                status = "pending"
                matched = {}
                stale_reason = None
                for cand in candidate_dirs:
                    verdict = inspect_run_dir(
                        cand, passage, context["unit_argument_sha256"], context["decisions_sha256"]
                    )
                    if verdict["status"] == "passed":
                        status = "passed"
                        matched = verdict
                        break
                    if verdict["status"] == "stale_argument" and stale_reason is None:
                        status = "stale_argument"
                        stale_reason = verdict["reason"]

                if status == "passed":
                    skip_count += 1
                else:
                    run_count += 1
                    if status == "stale_argument":
                        stale_count += 1

                rec_plans.append({
                    "unit_id": uid,
                    "source_id": source_id,
                    "rec_tag": rec_tag,
                    "passage": passage,
                    "as_chapter": as_chapter,
                    "unit_argument_sha256": context["unit_argument_sha256"],
                    "decisions_sha256": context["decisions_sha256"],
                    "status": status,
                    "stale_reason": stale_reason,
                    "passed_run_dir": matched.get("run_dir"),
                    "receipt_sha256": matched.get("receipt_sha256"),
                    "selection": selection,
                    "context": context,
                })

        planned_units.append({
            "unit_id": uid,
            "title": u.get("title", uid),
            "passage": passage,
            "as_chapter": as_chapter,
            "position": override.get("position"),
            "recordings": rec_plans,
        })

    # Estimated calls: ~3 per recording (argument-plan + write + review)
    return {
        "series": series_id,
        "series_dir": str(series_dir),
        "run_root": str(out_root),
        "unit_mode": use_unit_mode,
        "unit_count": len(planned_units),
        "recording_count": skip_count + run_count,
        "skip_count": skip_count,
        "run_count": run_count,
        "stale_count": stale_count,
        "estimated_model_calls": run_count * 3,
        "units": planned_units,
    }


def _classify_failure(
    run_result: dict[str, Any],
    run_dir: Path,
    passage: str,
) -> tuple[str, list[dict[str, str]]]:
    """Return ``('minor_only' | 'needs_rca', findings)``."""
    status = run_result.get("status")
    if status != "unresolved":
        problems = run_result.get("problems") or [f"status={status}"]
        findings = [
            {"slide": "", "criterion": str(status or "program"), "severity": "major", "evidence": str(p)}
            for p in problems
        ]
        return "needs_rca", findings

    slides_path, selection_path = _find_slides_and_selection(run_dir, passage)
    receipt_path = run_dir / "round1.semantic-eval.json"
    if slides_path and selection_path and receipt_path.is_file():
        findings = slide_eval.semantic_eval_findings(
            slides_path, selection_path, receipt_path, allow_published_policy=True
        )
    else:
        problems = run_result.get("problems") or ["unresolved without semantic eval receipt"]
        findings = [
            {"slide": "", "criterion": "program", "severity": "major", "evidence": str(p)}
            for p in problems
        ]

    if findings and all(f.get("severity") == "minor" for f in findings):
        return "minor_only", findings
    return "needs_rca", findings


SLIDES_REPAIR_LEDGER = "slides_one_off_repair_ledger.jsonl"
REPAIR_RECEIPT_FILENAME = "slides-repair-r1-receipt.json"


def _normalize_finding_category(criterion: str) -> str:
    crit = (criterion or "").strip().lower()
    if crit.startswith("argument"):
        return "argument"
    return crit or "other"


def _load_repair_ledger(ledger_path: Path | None) -> list[dict[str, Any]]:
    if ledger_path is None or not ledger_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _append_repair_ledger(ledger_path: Path, entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _scripture_normalization_diffs(run_dir: str | None) -> list[str]:
    """Compare raw writer scriptures vs normalized scriptures to surface timing/drop bugs fast."""
    if not run_dir:
        return []
    rd = Path(run_dir)
    if not rd.is_dir():
        return []
    calls_dir = rd / "calls"
    data_dir = rd / "data" / "chapter_slides"
    if not calls_dir.is_dir() or not data_dir.is_dir():
        return []
    ans_path = next(calls_dir.rglob("answer.json"), None)
    slide_path = next((p for p in data_dir.rglob("*.json") if p.name.count(".") == 1), None)
    if not ans_path or not slide_path:
        return []
    try:
        raw_slides = {s["first"]: s.get("scriptures") or [] for s in json.loads(ans_path.read_text()).get("slides", [])}
        norm_slides = {s["first"]: s.get("scriptures") or [] for s in json.loads(slide_path.read_text()).get("slides", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return []
    diffs: list[str] = []
    for first, raw_sc in raw_slides.items():
        norm_sc = norm_slides.get(first, [])
        if len(raw_sc) != len(norm_sc):
            diffs.append(f"{first}: writer={len(raw_sc)} ({[x.get('ref') for x in raw_sc]}) vs norm={len(norm_sc)} ({[x.get('slug') for x in norm_sc]})")
    return diffs


def _detect_repeated_attempt_findings(run_dir: str | None) -> list[dict[str, Any]]:
    """Flag any (slide, criterion) failing across >=2 consecutive attempts of the same unit.

    When the writer cannot clear the exact same (slide, criterion) across consecutive
    revisions (e.g. attempt-1 -> attempt-2 -> attempt-3), it strongly signals a code or
    timing/windowing deadlock rather than a one-off writer slip.
    """
    if not run_dir:
        return []
    rdir = Path(run_dir)
    if not rdir.name.startswith("attempt-"):
        return []
    udir = rdir.parent
    if not udir.is_dir():
        return []
    attempt_dirs = sorted(
        (p for p in udir.glob("attempt-*") if p.is_dir()),
        key=lambda p: (int(p.name.split("-", 1)[1]) if p.name.split("-", 1)[1].isdigit() else 999, p.name),
    )
    if len(attempt_dirs) < 2:
        return []
    per_attempt: list[tuple[str, dict[tuple[str, str], str]]] = []
    for adir in attempt_dirs:
        ev_path = adir / "round1.semantic-eval.json"
        if not ev_path.is_file():
            continue
        try:
            ev = json.loads(ev_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        failed: dict[tuple[str, str], str] = {}
        for chk in ev.get("checks") or []:
            if not chk.get("passed", True):
                key = (str(chk.get("slide") or ""), str(chk.get("criterion") or ""))
                failed[key] = str(chk.get("evidence") or "")
        per_attempt.append((adir.name, failed))
    if len(per_attempt) < 2:
        return []
    streaks: dict[tuple[str, str], list[str]] = {}
    best_streak: dict[tuple[str, str], tuple[list[str], str]] = {}
    for att_name, failed in per_attempt:
        for key in list(streaks.keys()):
            if key not in failed:
                del streaks[key]
        for key, evidence in failed.items():
            streaks.setdefault(key, []).append(att_name)
            cur = streaks[key]
            if len(cur) >= 2 and len(cur) >= len(best_streak.get(key, ([], ""))[0]):
                best_streak[key] = (list(cur), evidence)
    return [
        {
            "slide": slide,
            "criterion": criterion,
            "attempts": attempts,
            "streak": len(attempts),
            "evidence": evidence,
        }
        for (slide, criterion), (attempts, evidence) in sorted(best_streak.items())
    ]


def _classify_rejection_problem(msg: str) -> str:
    if "這一張沒有要點屬於它的 Claim" in msg:
        return "missing_claim_on_slide"
    if "他在講原文或文法" in msg:
        return "missing_original_grammar_note"
    if "無法在和合本" in msg:
        return "cuv_inline_note_span_mismatch"
    if "經文註解未對應本張已顯示的經節" in msg:
        return "orphaned_inline_note_no_scripture"
    if "要點" in msg and "但它的 source" in msg:
        return "point_source_sentence_mismatch"
    if "他在念" in msg or "它在念" in msg:
        return "unshown_read_aloud_scripture"
    if "綁同一句" in msg:
        return "duplicate_point_same_sentence"
    if "要點" in msg and "條" in msg:
        return "slide_point_count_limit"
    return "other"


def cross_series_rejection_red_flags(series_root: Path, *, min_series: int = 3) -> list[dict[str, Any]]:
    """Scan all series' rejected slide drafts and flag rejection patterns hitting >= `min_series` distinct series."""
    if not series_root.is_dir():
        return []
    by_cat: dict[str, dict[str, Any]] = {}
    for sdir in sorted(series_root.iterdir()):
        orch_dir = sdir / "slides-orchestrator"
        if not orch_dir.is_dir():
            continue
        for rf in orch_dir.rglob("*.rejected.json"):
            try:
                rd = json.loads(rf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for p in rd.get("problems") or []:
                cat = _classify_rejection_problem(str(p))
                if cat == "other":
                    continue
                entry = by_cat.setdefault(cat, {"category": cat, "count": 0, "series": set()})
                entry["count"] += 1
                entry["series"].add(sdir.name)
    flags = [
        {"category": e["category"], "count": e["count"], "series_count": len(e["series"]), "series": sorted(e["series"])}
        for e in by_cat.values()
        if len(e["series"]) >= min_series
    ]
    flags.sort(key=lambda item: (-item["series_count"], -item["count"], item["category"]))
    return flags


def render_report(state: dict[str, Any], *, ledger_path: Path | None = None) -> str:
    """Render deterministic failure/RCA markdown report with cross-series ledger alerts."""
    lines = [
        f"# 系列單元投影片執行報告：{state['series']}",
        "",
        f"- 更新時間：`{state.get('updated_at', '')}`",
    ]
    units = state.get("units") or {}
    passed_units = 0
    issue_rows: list[str] = []
    norm_diffs: list[str] = []
    deadlock_alerts: list[str] = []
    current_categories: dict[str, list[str]] = {}
    for uid in sorted(units):
        u = units[uid]
        recs = u.get("recordings") or {}
        if recs and all(r.get("status") == "passed" for r in recs.values()):
            passed_units += 1
        preview = u.get("preview") or {}
        if preview.get("status") == "stage_blocked":
            err = str(preview.get("error") or "").replace("|", "/").replace("\n", " ")
            issue_rows.append(f"| {uid} | `__preview__` | `stage_blocked` | stage | `major` | {err} | `` |")
        for source_id, r in recs.items():
            st = r.get("status")
            if st == "passed":
                continue
            findings = r.get("findings") or []
            for f in findings:
                cat = _normalize_finding_category(str(f.get("criterion") or ""))
                current_categories.setdefault(cat, []).append(f"{uid}({f.get('slide', '')})")
            severities = sorted({f.get("severity", "major") for f in findings}) or ["major"]
            gate = r.get("gate") or "semantic_eval"
            verbatim = "；".join(
                f"{f.get('slide', '')} {f.get('criterion', '')}: {f.get('evidence', '')}".strip()
                for f in findings
            ) or str(r.get("error") or "")
            issue_rows.append(
                f"| {uid} | {source_id} | `{st}` | {gate} | `{','.join(severities)}` | "
                f"{verbatim.replace('|', '/').replace(chr(10), ' ')} | `{r.get('run_dir', '')}` |"
            )
            for diff in _scripture_normalization_diffs(r.get("run_dir")):
                norm_diffs.append(f"- **{uid}** (`{source_id}`): {diff}")
            for dl in _detect_repeated_attempt_findings(r.get("run_dir")):
                deadlock_alerts.append(
                    f"- **{uid}** (`{dl['slide']} {dl['criterion']}`)：連續 **{dl['streak']}** 輪重複失敗"
                    f"（{' → '.join(dl['attempts'])}）→ **疑似程式／檢核死鎖，嚴禁當偶發直接重跑**；"
                    f"原文：{dl['evidence'][:140].replace(chr(10), ' ')}"
                )

    lines.extend([
        f"- 單元進度：**{passed_units} / {len(units)}** 全部通過",
        "",
    ])
    if deadlock_alerts:
        lines.extend([
            "## 疑似程式死鎖告警（DEADLOCK / SYSTEMIC SUSPECT — 連續多輪同項失敗）",
            "",
            *deadlock_alerts,
            "",
        ])
    if not issue_rows:
        lines.append("所有單元錄音皆已通過，無失敗或待 RCA 項目。")
    else:
        lines.extend([
            "## 未通過 / 待 RCA 清單",
            "",
            "| 單元 | 堂次 | 狀態 | 卡關處 | Severity | 評審／錯誤原文 | 資料夾路徑 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            *issue_rows,
        ])
    if norm_diffs:
        lines.extend([
            "",
            "## Writer vs 正規化經文差異（疑似 timing / reads_scripture 漏判）",
            "",
            *norm_diffs,
        ])
    prior_ledger = _load_repair_ledger(ledger_path)
    if prior_ledger and current_categories:
        by_cat: dict[str, set[str]] = {}
        for row in prior_ledger:
            s = str(row.get("series") or "")
            if s and s != state.get("series"):
                by_cat.setdefault(str(row.get("category") or "other"), set()).add(s)
        escalations = [
            f"- **`{cat}`**（跨系列復現：先前已於 {', '.join(sorted(by_cat[cat]))} 定點修補；本系列再見於 {', '.join(sorted(set(hits)))}）→ **升格為 SYSTEMIC ISSUE，須改程式或 prompt 根治**"
            for cat, hits in sorted(current_categories.items())
            if cat in by_cat
        ]
        if escalations:
            lines.extend([
                "",
                "## 跨系列台帳升格警示（SYSTEMIC CANDIDATE）",
                "",
                *escalations,
            ])
    if ledger_path is not None and ledger_path.parent.is_dir():
        red_flags = cross_series_rejection_red_flags(ledger_path.parent)
        if red_flags:
            lines.extend([
                "",
                "## 跨系列確定性退回紅燈（>= 3 系列）",
                "",
                *[
                    f"- **`{rf['category']}`**：跨 **{rf['series_count']}** 個系列累計 **{rf['count']}** 次退回（優先做系統 RCA）"
                    for rf in red_flags
                ],
            ])
    return "\n".join(lines) + "\n"


def orchestrate(
    config: dict[str, Any],
    *,
    run_root: Path | None = None,
    data_dir: Path | None = None,
    workers: int = 1,
    do_run: bool = False,
    do_stage: bool = False,
    wait_on_quota: bool = False,
    check_db: bool = False,
    unit_mode: bool | None = None,
    review_model: str | None = None,
    max_revisions: int = 2,
    run_fn: Any = None,
    stage_fn: Any = None,
    sleep_fn: Any = time.sleep,
) -> tuple[int, dict[str, Any]]:
    """Execute plan -> optional run (<=3 workers, severity gate) -> optional stage -> report."""
    if not isinstance(workers, int) or workers < 1 or workers > MAX_WORKERS:
        raise ValueError(f"--workers must be between 1 and {MAX_WORKERS} (got {workers!r})")

    plan = plan_series(config, run_root=run_root, check_db=check_db, unit_mode=unit_mode)
    use_unit_mode = bool(plan.get("unit_mode"))
    out_root = Path(plan["run_root"])
    out_root.mkdir(parents=True, exist_ok=True)
    resolved_data_dir = Path(data_dir or config.get("data_dir") or DATA_BASE_PATH).resolve()
    state_path = out_root / "state.json"
    state = _load_state(state_path, plan["series"])
    state["unit_mode"] = use_unit_mode
    state_lock = threading.Lock()

    runner = run_fn or subunit_slides.run
    stager = stage_fn or slide_preview.stage

    # Sync plan results into state (preserving any prior metadata while updating current status)
    for u in plan["units"]:
        uid = u["unit_id"]
        u_entry = state["units"].setdefault(uid, {"passage": u["passage"], "as_chapter": u["as_chapter"], "recordings": {}})
        u_entry["passage"] = u["passage"]
        u_entry["as_chapter"] = u["as_chapter"]
        for r in u["recordings"]:
            sid = r["source_id"]
            if r["status"] == "passed":
                u_entry["recordings"][sid] = {
                    "status": "passed",
                    "run_dir": r["passed_run_dir"],
                    "receipt_sha256": r["receipt_sha256"],
                    "unit_argument_sha256": r["unit_argument_sha256"],
                    "decisions_sha256": r["decisions_sha256"],
                }
            else:
                u_entry["recordings"][sid] = {
                    "status": r["status"],
                    "stale_reason": r["stale_reason"],
                    "unit_argument_sha256": r["unit_argument_sha256"],
                    "decisions_sha256": r["decisions_sha256"],
                }

    def save_state_locked() -> None:
        state["updated_at"] = _now_iso()
        _atomic_write_json(state_path, state)

    def run_single_unit(u: dict[str, Any]) -> None:
        uid = u["unit_id"]
        for r in u["recordings"]:
            if r["status"] == "passed":
                continue
            sid = r["source_id"]
            rec_root = (out_root / uid) if (use_unit_mode and not r["rec_tag"]) else (out_root / uid / r["rec_tag"])
            attempt_1 = rec_root / "attempt-1"
            prepared = (r["selection"], r["context"])

            def invoke_with_quota(out_dir: Path, revise_from: Path | None = None) -> dict[str, Any]:
                out_dir.mkdir(parents=True, exist_ok=True)
                kwargs: dict[str, Any] = {"prepared": prepared, "revise_from": revise_from}
                if review_model is not None:
                    kwargs["review_model"] = review_model
                waits = 0
                timeout_retries = 0
                while True:
                    try:
                        return runner(
                            resolved_data_dir,
                            r["passage"],
                            uid,
                            out_dir,
                            **kwargs,
                        )
                    except Exception as exc:  # noqa: BLE001
                        if failover.is_quota_error(exc) and wait_on_quota and waits < 24:
                            waits += 1
                            sleep_fn(failover.reset_seconds(str(exc)))
                            continue
                        if "TimeoutExpired" in str(exc) and timeout_retries < 1:
                            timeout_retries += 1
                            # Remove incomplete RecordedClient call dirs (missing answer.json) so the retry
                            # is not blocked by `One-shot request has no recorded answer; no automatic retry`.
                            for base_name in ("calls", "argument-plan", "diagram-plan", "round1.semantic-eval.reviewer"):
                                base_dir = out_dir / base_name
                                if not base_dir.is_dir():
                                    continue
                                for req_file in list(base_dir.rglob("request.json")):
                                    cdir = req_file.parent
                                    if not (cdir / "answer.json").is_file():
                                        shutil.rmtree(cdir, ignore_errors=True)
                            # Drop Codex reasoning_effort from high -> medium on timeout retry to break
                            # deterministic >600s high-reasoning loops (e.g. 2 Cor (1) U06).
                            if runner is subunit_slides.run:
                                kwargs["slide_reasoning_effort"] = "medium"
                            sleep_fn(5)
                            continue
                        raise

            with state_lock:
                state["units"][uid]["recordings"][sid] = {
                    "status": "running",
                    "run_dir": str(attempt_1),
                    "unit_argument_sha256": r["unit_argument_sha256"],
                    "decisions_sha256": r["decisions_sha256"],
                }
                save_state_locked()

            try:
                res1 = invoke_with_quota(attempt_1)
            except Exception as exc:  # noqa: BLE001
                rec_state = {
                    "status": "interrupted" if failover.is_quota_error(exc) else "needs_rca",
                    "gate": "quota" if failover.is_quota_error(exc) else "exception",
                    "error": str(exc),
                    "run_dir": str(attempt_1),
                    "unit_argument_sha256": r["unit_argument_sha256"],
                    "decisions_sha256": r["decisions_sha256"],
                }
                with state_lock:
                    state["units"][uid]["recordings"][sid] = rec_state
                    save_state_locked()
                continue

            if res1.get("status") == "passed":
                receipt_p = Path(res1["receipt"]) if res1.get("receipt") else (attempt_1 / "round1.semantic-eval.json")
                rec_state = {
                    "status": "passed",
                    "run_dir": str(attempt_1),
                    "receipt_sha256": chapter_exposition.file_sha256(receipt_p) if receipt_p.is_file() else None,
                    "unit_argument_sha256": r["unit_argument_sha256"],
                    "decisions_sha256": r["decisions_sha256"],
                }
            elif use_unit_mode and res1.get("status") == "unresolved":
                prev_dir = attempt_1
                last_res = res1
                rec_state = None
                for rev_idx in range(1, max(1, max_revisions) + 1):
                    next_dir = rec_root / f"attempt-{rev_idx + 1}"
                    try:
                        cur_res = invoke_with_quota(next_dir, revise_from=prev_dir)
                    except Exception as exc:  # noqa: BLE001
                        rec_state = {
                            "status": "interrupted" if failover.is_quota_error(exc) else "needs_attention",
                            "gate": "quota" if failover.is_quota_error(exc) else "exception",
                            "error": str(exc),
                            "run_dir": str(next_dir),
                            "revised_from": str(prev_dir),
                            "unit_argument_sha256": r["unit_argument_sha256"],
                            "decisions_sha256": r["decisions_sha256"],
                        }
                        break
                    last_res = cur_res
                    if cur_res.get("status") == "passed":
                        receipt_p = Path(cur_res["receipt"]) if cur_res.get("receipt") else (next_dir / "round1.semantic-eval.json")
                        rec_state = {
                            "status": "passed",
                            "run_dir": str(next_dir),
                            "revised_from": str(prev_dir),
                            "receipt_sha256": chapter_exposition.file_sha256(receipt_p) if receipt_p.is_file() else None,
                            "unit_argument_sha256": r["unit_argument_sha256"],
                            "decisions_sha256": r["decisions_sha256"],
                        }
                        break
                    prev_dir = next_dir
                    if cur_res.get("status") != "unresolved":
                        break
                if rec_state is None:
                    _, final_findings = _classify_failure(last_res, prev_dir, r["passage"])
                    rec_state = {
                        "status": "needs_attention",
                        "gate": last_res.get("status") or "semantic_eval",
                        "run_dir": str(prev_dir),
                        "findings": final_findings,
                        "unit_argument_sha256": r["unit_argument_sha256"],
                        "decisions_sha256": r["decisions_sha256"],
                    }
            else:
                route, findings = _classify_failure(res1, attempt_1, r["passage"])
                if not use_unit_mode and route == "minor_only":
                    attempt_2 = rec_root / "attempt-2-revise"
                    try:
                        res2 = invoke_with_quota(attempt_2, revise_from=attempt_1)
                    except Exception as exc:  # noqa: BLE001
                        rec_state = {
                            "status": "interrupted" if failover.is_quota_error(exc) else "needs_rca",
                            "gate": "quota" if failover.is_quota_error(exc) else "exception",
                            "error": str(exc),
                            "run_dir": str(attempt_2),
                            "unit_argument_sha256": r["unit_argument_sha256"],
                            "decisions_sha256": r["decisions_sha256"],
                        }
                    else:
                        if res2.get("status") == "passed":
                            receipt_p = Path(res2["receipt"]) if res2.get("receipt") else (attempt_2 / "round1.semantic-eval.json")
                            rec_state = {
                                "status": "passed",
                                "run_dir": str(attempt_2),
                                "revised_from": str(attempt_1),
                                "receipt_sha256": chapter_exposition.file_sha256(receipt_p) if receipt_p.is_file() else None,
                                "unit_argument_sha256": r["unit_argument_sha256"],
                                "decisions_sha256": r["decisions_sha256"],
                            }
                        else:
                            _, findings2 = _classify_failure(res2, attempt_2, r["passage"])
                            rec_state = {
                                "status": "blocked",
                                "gate": res2.get("status") or "semantic_eval",
                                "run_dir": str(attempt_2),
                                "revised_from": str(attempt_1),
                                "findings": findings2,
                                "unit_argument_sha256": r["unit_argument_sha256"],
                                "decisions_sha256": r["decisions_sha256"],
                            }
                else:
                    rec_state = {
                        "status": "needs_attention" if use_unit_mode else "needs_rca",
                        "gate": res1.get("status") or "semantic_eval",
                        "run_dir": str(attempt_1),
                        "findings": findings,
                        "unit_argument_sha256": r["unit_argument_sha256"],
                        "decisions_sha256": r["decisions_sha256"],
                    }

            with state_lock:
                state["units"][uid]["recordings"][sid] = rec_state
                save_state_locked()
        if do_stage:
            stage_single_unit(u)

    stage_lock = threading.Lock()
    staged_in_run: set[str] = set()

    def stage_single_unit(u: dict[str, Any]) -> None:
        uid = u["unit_id"]
        with stage_lock:
            if uid in staged_in_run:
                return
            with state_lock:
                u_state = state["units"][uid]
                rec_map = u_state["recordings"]
                ordered_dirs = []
                all_passed = True
                for r in u["recordings"]:
                    rec_info = rec_map.get(r["source_id"]) or {}
                    if rec_info.get("status") != "passed" or not rec_info.get("run_dir"):
                        all_passed = False
                        break
                    ordered_dirs.append(Path(rec_info["run_dir"]))
            if not all_passed or not ordered_dirs:
                return
            as_ch = u["as_chapter"] if u["as_chapter"] != u["passage"] else None
            try:
                staged = stager(resolved_data_dir, u["passage"], uid, ordered_dirs, as_chapter=as_ch)
            except Exception as exc:  # noqa: BLE001
                preview_res: dict[str, Any] = {"status": "stage_blocked", "error": str(exc)}
            else:
                preview_res = staged
            with state_lock:
                state["units"][uid]["preview"] = preview_res
                save_state_locked()
            staged_in_run.add(uid)

    if do_run:
        units_to_run = [u for u in plan["units"] if any(r["status"] != "passed" for r in u["recordings"])]
        if workers == 1 or len(units_to_run) <= 1:
            for u in units_to_run:
                run_single_unit(u)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(run_single_unit, units_to_run))

    # Stage any already-passed units that were skipped during do_run
    if do_stage:
        for u in plan["units"]:
            stage_single_unit(u)

    save_state_locked()
    ledger_path = resolved_data_dir / "unit_argument_series" / SLIDES_REPAIR_LEDGER
    report_path = out_root / "report.md"
    report_path.write_text(render_report(state, ledger_path=ledger_path), encoding="utf-8")

    all_ok = all(
        r.get("status") == "passed"
        for u in state["units"].values()
        for r in (u.get("recordings") or {}).values()
    )
    summary = {
        "series": plan["series"],
        "mode": "run" if do_run else ("stage" if do_stage else "plan"),
        "workers": workers,
        "run_root": str(out_root),
        "state_path": str(state_path),
        "report_path": str(report_path),
        "unit_count": plan["unit_count"],
        "skip_count": plan["skip_count"],
        "run_count": plan["run_count"],
        "stale_count": plan["stale_count"],
        "estimated_model_calls": plan["estimated_model_calls"],
        "all_passed": all_ok,
    }
    return (0 if all_ok else 1), summary


def repair_unit_once(
    config: dict[str, Any],
    unit_id: str,
    *,
    run_root: Path | None = None,
    data_dir: Path | None = None,
    review_model: str | None = None,
    run_fn: Any = None,
    stage_fn: Any = None,
) -> dict[str, Any]:
    """Bounded 1-round targeted repair for a single isolated one-off unit + ledger append.

    Fail-closed:
    - Refuses if `slides-repair-r1-receipt.json` already exists for `unit_id`.
    - Preserves all prior `attempt-*` directories untouched; writes `attempt-<last+1>`.
    - Appends repaired findings to `unit_argument_series/slides_one_off_repair_ledger.jsonl`.
    - Stages immediately into `/admin/wang/slide-previews` if independent eval passes.
    """
    resolved_data_dir = Path(data_dir) if data_dir is not None else Path(DATA_BASE_PATH)
    cfg = {**config, "only_units": [unit_id], "data_dir": str(resolved_data_dir)}
    plan = plan_series(cfg, run_root=run_root, unit_mode=True)
    out_root = Path(plan["run_root"])
    unit_plan = next((u for u in plan["units"] if u["unit_id"] == unit_id), None)
    if unit_plan is None:
        raise ValueError(f"Unit {unit_id} not found in series {plan['series']}")
    rec = unit_plan["recordings"][0]
    if rec["status"] == "passed":
        raise ValueError(f"Unit {unit_id} already passed; no repair needed")

    unit_dir = out_root / unit_id
    receipt_path = unit_dir / REPAIR_RECEIPT_FILENAME
    if receipt_path.is_file():
        raise ValueError(f"Unit {unit_id} already used its 1-round bounded repair ({receipt_path})")

    attempts = sorted(
        (p for p in unit_dir.glob("attempt-*") if p.is_dir() and p.name.split("-", 1)[1].isdigit()),
        key=lambda p: int(p.name.split("-", 1)[1]),
    )
    if not attempts:
        raise ValueError(f"Unit {unit_id} has no prior attempt-* directory to repair from")
    prev_dir = attempts[-1]
    next_idx = int(prev_dir.name.split("-", 1)[1]) + 1
    next_dir = unit_dir / f"attempt-{next_idx}"

    prev_eval = prev_dir / "round1.semantic-eval.json"
    findings_before: list[dict[str, Any]] = []
    if prev_eval.is_file():
        try:
            checks = json.loads(prev_eval.read_text(encoding="utf-8")).get("checks") or []
            findings_before = [c for c in checks if not c.get("passed")]
        except (OSError, ValueError):
            findings_before = []

    runner = run_fn or subunit_slides.run
    stager = stage_fn or slide_preview.stage
    prepared = (rec["selection"], rec["context"])
    res = runner(
        resolved_data_dir,
        rec["passage"],
        unit_id,
        next_dir,
        prepared=prepared,
        revise_from=prev_dir if prev_eval.is_file() else None,
        review_model=review_model or "gemini-4-neon-high",
    )
    passed = res.get("status") == "passed"
    now = _now_iso()

    ledger_path = resolved_data_dir / "unit_argument_series" / SLIDES_REPAIR_LEDGER
    ledger_rows = [
        {
            "timestamp": now,
            "series": plan["series"],
            "unit_id": unit_id,
            "slide": f.get("slide") or "",
            "criterion": f.get("criterion") or "",
            "category": _normalize_finding_category(str(f.get("criterion") or "")),
            "evidence": str(f.get("evidence") or "")[:300],
            "repaired_from": str(prev_dir),
            "repair_dir": str(next_dir),
            "passed_after": passed,
        }
        for f in (findings_before or [{"slide": "", "criterion": "unknown", "evidence": "manual repair"}])
    ]
    _append_repair_ledger(ledger_path, ledger_rows)

    preview_res: dict[str, Any] | None = None
    if passed:
        as_ch = unit_plan["as_chapter"] if unit_plan["as_chapter"] != unit_plan["passage"] else None
        try:
            preview_res = stager(resolved_data_dir, unit_plan["passage"], unit_id, [next_dir], as_chapter=as_ch)
        except Exception as exc:  # noqa: BLE001
            preview_res = {"status": "stage_blocked", "error": str(exc)}

    receipt = {
        "schema_version": "slides-repair-r1.v1",
        "timestamp": now,
        "series": plan["series"],
        "unit_id": unit_id,
        "repaired_from": str(prev_dir),
        "repair_dir": str(next_dir),
        "findings_before": findings_before,
        "status_after": "passed" if passed else str(res.get("status") or "unresolved"),
        "preview": preview_res,
    }
    _atomic_write_json(receipt_path, receipt)

    # Refresh state.json & report.md if present
    state_path = out_root / "state.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        u_entry = state.setdefault("units", {}).setdefault(unit_id, {"passage": unit_plan["passage"], "as_chapter": unit_plan["as_chapter"], "recordings": {}})
        sid = rec["source_id"]
        if passed:
            eval_p = Path(res["receipt"]) if res.get("receipt") else (next_dir / "round1.semantic-eval.json")
            u_entry["recordings"][sid] = {
                "status": "passed",
                "run_dir": str(next_dir),
                "revised_from": str(prev_dir),
                "receipt_sha256": chapter_exposition.file_sha256(eval_p) if eval_p.is_file() else None,
                "unit_argument_sha256": rec["unit_argument_sha256"],
                "decisions_sha256": rec["decisions_sha256"],
            }
            if preview_res is not None:
                u_entry["preview"] = preview_res
        else:
            _, final_findings = _classify_failure(res, next_dir, rec["passage"])
            u_entry["recordings"][sid] = {
                "status": "needs_attention",
                "gate": res.get("status") or "semantic_eval",
                "run_dir": str(next_dir),
                "revised_from": str(prev_dir),
                "findings": final_findings,
                "unit_argument_sha256": rec["unit_argument_sha256"],
                "decisions_sha256": rec["decisions_sha256"],
            }
        state["updated_at"] = now
        _atomic_write_json(state_path, state)
        (out_root / "report.md").write_text(render_report(state, ledger_path=ledger_path), encoding="utf-8")

    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Series unit listening slides orchestrator")
    parser.add_argument("--config", type=Path, default=None, help="Path to series slides config JSON")
    parser.add_argument("--series-dir", type=Path, default=None, help="Series directory under unit_argument_series (no config file needed)")
    parser.add_argument("--run-root", type=Path, default=None, help="Override orchestrator run directory")
    parser.add_argument("--data-dir", type=Path, default=None, help="Override DATA_BASE_PATH")
    parser.add_argument("--run", dest="do_run", action="store_true", help="Execute generation/review for pending units")
    parser.add_argument("--stage", dest="do_stage", action="store_true", help="Stage passed units into preview area")
    parser.add_argument("--repair", nargs="+", metavar="UNIT", default=None, help="Bounded 1-round targeted repair for isolated one-off unit(s) + ledger append")
    parser.add_argument("--workers", type=int, default=1, help=f"Parallel unit workers (1..{MAX_WORKERS})")
    parser.add_argument("--wait-on-quota", action="store_true", help="Sleep until quota reset on rate-limit errors")
    parser.add_argument("--check-db", action="store_true", help="Verify local unit-argument.json matches DB change_set")
    parser.add_argument("--unit-mode", action="store_true", help="Run multi-recording units in unified unit_mode (#959)")
    parser.add_argument("--review-model", default=None, help="Reviewer model for semantic Eval (e.g. gemini-4-neon-high)")
    args = parser.parse_args(argv)

    if args.config is not None:
        config = json.loads(args.config.read_text(encoding="utf-8"))
    elif args.series_dir is not None:
        series_dir = args.series_dir.resolve()
        default_cfg = series_dir / "slides-config.json"
        if default_cfg.is_file():
            config = json.loads(default_cfg.read_text(encoding="utf-8"))
        else:
            config = {"series": series_dir.name, "series_dir": str(series_dir)}
    else:
        parser.error("Provide --series-dir or --config")
    if args.repair:
        results = [
            repair_unit_once(
                config,
                uid,
                run_root=args.run_root,
                data_dir=args.data_dir,
                review_model=args.review_model,
            )
            for uid in args.repair
        ]
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r.get("status_after") == "passed" for r in results) else 1
    rc, summary = orchestrate(
        config,
        run_root=args.run_root,
        data_dir=args.data_dir,
        workers=args.workers,
        do_run=args.do_run,
        do_stage=args.do_stage,
        wait_on_quota=args.wait_on_quota,
        check_db=args.check_db,
        unit_mode=True if args.unit_mode else None,
        review_model=args.review_model,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
