"""Compile a chapter's listening plan from series argument units (WKP-637).

The public listening page reads a chapter's `listening-units.json`: Units, their Sub-units, the
exact source paragraphs of each, and an installed bundle of reviewed slides per Sub-unit.
The older plans were built from Claim groups; here every series argument unit (U01–U16 of
`segmentation.json`) becomes one Unit and every recording of it one Sub-unit, because the
build gives one Sub-unit one recording.

Nothing here writes outside `bundles_root`, and a bundle is content-addressed and inert until a
plan names it. The plan is returned; publishing it is `chapter_unit_publish`.

The series source file and the published transcript hold the same words and times but are
different files, so a plan input records what the build needs to prove that again from the
published transcript (see `chapter_listening_units.series_rows_sha256`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from backend.pipeline import chapter_exposition, chapter_slide_eval, chapter_slides
from backend.pipeline.argument_source import project_argument_source
from backend.pipeline.chapter_listening_units import bundle_directory, series_rows_sha256
from backend.pipeline.chapter_series_slide_input import time_corrections
from backend.pipeline.chapter_slide_claims import digest
from backend.pipeline.source_projection import project_script


def _run_files(run: Path, run_passage: str) -> tuple[Path, Path, Path]:
    slides = next(p for p in sorted((run / "data" / "chapter_slides" / run_passage).glob("*.json"))
                  if p.name.count(".") == 1)
    selection = run / "data" / "chapter_exposition" / run_passage / slides.name
    return slides, selection, run / "round1.semantic-eval.json"


def install_bundle(bundles_root: Path, lecture: str, slides: Path, selection: Path, receipt: Path) -> str:
    """Install one reviewed Sub-unit bundle, named by the hash of its three files."""
    hashes = {"slides": chapter_exposition.file_sha256(slides),
              "selection": chapter_exposition.file_sha256(selection),
              "semantic-eval": chapter_exposition.file_sha256(receipt)}
    bundle = digest(hashes)
    target = bundle_directory(bundles_root, bundle)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".series-bundle-", dir=target.parent) as scratch:
            staged = Path(scratch) / "bundle"
            staged.mkdir()
            for name, source in (("slides", slides), ("selection", selection), ("semantic-eval", receipt)):
                shutil.copyfile(source, staged / f"{lecture}.{name}.json")
            staged.rename(target)
    for name, source in (("slides", slides), ("selection", selection), ("semantic-eval", receipt)):
        if chapter_exposition.file_sha256(target / f"{lecture}.{name}.json") != hashes[name]:
            raise ValueError("Installed bundle does not match the reviewed files")
    return bundle


def _package_rows(series_dir: Path, source_id: str):
    segmentation = json.loads((series_dir / "segmentation.json").read_text())
    source = next(row for row in segmentation["sources"] if row["source_id"] == source_id)
    return project_argument_source(json.loads(Path(source["file"]).read_text())).spoken_rows


def compile_chapter(data_root: Path, series_dir: Path, units: list[dict], *, bundles_root: Path,
                    base_plan: dict | None = None) -> dict:
    """One chapter's plan from `units` (in listening order).

    Each unit: {unit_id, key, passage, title, runs: [{dir, run_passage}], number?}. A run is the
    `--out` of a passing `chapter_subunit_slides`, one per recording in playing order.
    `base_plan` is an existing plan the new units go in front of (太5: U01 before the older units)."""
    plan = json.loads(json.dumps(base_plan)) if base_plan else {
        "schema_version": "chapter-listening-units-v1", "ticket": 637,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "published", "inputs": [], "deferred_groups": [], "non_argument_exclusions": [],
        "playback_sequence": "subunit", "catalog_mode": "units_only"}
    inputs = {row["source_id"]: row for row in plan["inputs"]}
    new_units, used = {}, {}
    for number, unit in enumerate(units, unit_start(plan)):
        groups, order, subs = [], [], []
        for position, run in enumerate(unit["runs"], 1):
            slides_path, selection_path, receipt = _run_files(Path(run["dir"]), run["run_passage"])
            if problems := chapter_slide_eval.semantic_eval_problems(
                    slides_path, selection_path, receipt, allow_published_policy=True):
                raise ValueError(f"{unit['unit_id']}: slides did not pass semantic Eval: {problems}")
            selection = json.loads(selection_path.read_text())
            slides = json.loads(slides_path.read_text())
            lecture, source_id = selection["lecture"], selection["source_id"]
            pieces = chapter_slides.kept_pieces(selection)
            keys = [p["source_paragraph_key"] for p in pieces]
            used.setdefault(source_id, {"lecture": lecture, "series_sha": selection["transcript_sha256"],
                                        "keys": set()})["keys"].update(keys)
            group = f"{source_id}:{unit['unit_id']}"
            groups.append({
                "key": group, "source_id": source_id, "lecture": lecture, "group_id": unit["unit_id"],
                "title": unit["title"], "placement": "direct", "decision_provenance": "series_argument_unit",
                "paragraph_keys": keys,
                "source_ranges": [{"paragraph_key": p["source_paragraph_key"], "start": p["start"],
                                   "end": p["end"], "text": p["text"]} for p in pieces]})
            order += [{"group_key": group, "source_id": source_id, "lecture_number": position,
                       "paragraph_key": p["source_paragraph_key"], "start": p["start"], "end": p["end"]}
                      for p in pieces]
            subs.append({
                "id": unit["unit_id"] if len(unit["runs"]) == 1 else f"{unit['unit_id']}-{position}",
                "group_id": unit["unit_id"], "title": unit["title"], "group_keys": [group],
                "reviewed_slide_bundle": install_bundle(bundles_root, lecture, slides_path, selection_path, receipt),
                "unit_argument_sha256": slides["claim_context"]["unit_argument_sha256"]})
        new_units[unit["key"]] = {
            "unit_number": unit.get("number", number), "passage": unit["passage"], "title": unit["title"],
            "groups": groups, "playback_order": order,
            "paragraph_envelope_seconds": sum(row["end"] - row["start"] for row in order), "sub_units": subs}
    for source_id, info in used.items():
        entry = _input(data_root, series_dir, source_id, info, series_dir_corrections=True)
        inputs[source_id] = entry if source_id not in inputs else {**inputs[source_id], **entry}
    plan["inputs"] = list(inputs.values())
    plan["units"] = {**new_units, **{k: v for k, v in plan.get("units", {}).items() if k not in new_units}}
    return plan


def unit_start(plan: dict) -> int:
    """New units are numbered from 1 in an empty plan; in front of older units they take 0."""
    return 0 if plan.get("units") else 1


def _input(data_root: Path, series_dir: Path, source_id: str, info: dict, *, series_dir_corrections: bool) -> dict:
    lecture, keys = info["lecture"], sorted(info["keys"])
    transcript = data_root / "script_published" / f"{lecture}.json"
    published = project_script(json.loads(transcript.read_text())["script"]).spoken_rows
    corrections = time_corrections(series_dir, source_id)
    package = _package_rows(series_dir, source_id)
    for key in keys:
        row, mine = published[int(key[1:]) - 1], package[int(key[1:]) - 1]
        # The only difference allowed is the editor's 「~~」 in front of a paragraph (太（三）3, S0013).
        if (row["start_time"], row["end_time"]) != (mine["start_time"], mine["end_time"]) \
                or mine["text"] not in (row["text"], "~~" + row["text"]):
            raise ValueError(f"The series source and the published transcript differ at {lecture} {key}")
    return {
        "lecture": lecture, "source_id": source_id,
        "source_sha256": chapter_exposition.file_sha256(transcript),
        "series_source_sha256": info["series_sha"],
        "changeset": f"series:{source_id}",
        "used_paragraph_keys": keys,
        "used_rows_sha256": series_rows_sha256(published, keys, corrections),
        **({"time_corrections": [corrections[key] for key in keys if key in corrections]}
           if any(key in corrections for key in keys) else {}),
    }


def main():
    from backend.api.config import DATA_BASE_PATH

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("spec", type=Path, help='{"series_dir", "chapters": {passage: [unit, ...]}}')
    parser.add_argument("--data-root", type=Path, default=Path(DATA_BASE_PATH))
    parser.add_argument("--bundles-root", type=Path, required=True,
                        help="where bundles are installed (a chapter's plan folder, or a trial folder)")
    parser.add_argument("--output", type=Path, required=True, help="directory for the compiled plans")
    args = parser.parse_args()
    spec = json.loads(args.spec.read_text())
    args.output.mkdir(parents=True, exist_ok=True)
    for passage, units in spec["chapters"].items():
        existing = args.data_root / "chapter_exposition" / passage / "listening-units.json"
        base = json.loads(existing.read_text()) if existing.is_file() and spec.get("keep_existing", {}).get(passage) else None
        plan = compile_chapter(args.data_root, Path(spec["series_dir"]), units,
                               bundles_root=args.bundles_root, base_plan=base)
        (args.output / f"{passage}.listening-units.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2))
        print(passage, "units:", list(plan["units"]), "inputs:", len(plan["inputs"]))


if __name__ == "__main__":
    main()
