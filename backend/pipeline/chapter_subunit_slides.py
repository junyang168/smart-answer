"""Listening slides made one sub-unit at a time.

Owner 2026-11-18: one model call wrote a whole lecture's slides (27–36 slides over
400+ sentences), one call reviewed them all and one call rewrote them all. Points
were merged and arrived late, his answers were dropped, a revision removed a diagram
from a slide nobody flagged, and calls hit the 10-minute limit. 「do it in sub unit」.

A sub-unit is the listening plan's own part of a unit (`listening-units.json`
`sub_units`), backed by argument groups with their exact source ranges. For each one:

1. its selection is exactly those source ranges, the same rows the listening build
   checks a reviewed bundle against;
2. its Claim outline is compiled from the knowledge instance against that selection,
   so only Claims he argues inside the sub-unit come along;
3. a recorded plan binds indispensable inferences to the selected transcript, then
   the slide model writes once against those requirements;
4. Jev and the program correct supported timing, and independent Eval reports
   any remaining findings without rewriting the sub-unit.

Nothing is written to DATA_BASE_DIR: `stage` copies a passing sub-unit into a new
bundle directory only when called, and the plan is changed separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path

from backend.pipeline import chapter_exposition, chapter_slide_arguments, chapter_slide_diagram_timing, chapter_slide_eval, chapter_slide_point_timing, chapter_slides
from backend.pipeline.chapter_material import CHAPTERS, resolve_chapter

SLIDE_MODEL = "gpt-6.1-sol"
REVIEW_MODEL = "claude-opus-5-5"


def plan_path(data_root: Path, passage: str) -> Path:
    return data_root / "chapter_exposition" / passage / "listening-units.json"


def find(plan: dict, sub_id: str) -> tuple[str, dict, dict, list[dict]]:
    for unit_passage, unit in plan["units"].items():
        for sub in unit["sub_units"]:
            if sub["id"] == sub_id:
                groups = [g for g in unit["groups"] if g["key"] in sub["group_keys"]]
                return unit_passage, unit, sub, groups
    raise KeyError(f"No sub-unit {sub_id}")


def subunit_selection(plan: dict, passage: str, sub_id: str) -> tuple[str, dict]:
    """The sub-unit's own source ranges as a selection record (one lecture)."""
    unit_passage, _, sub, groups = find(plan, sub_id)
    sources = {g["source_id"] for g in groups}
    if len(sources) != 1:
        raise ValueError(f"Sub-unit {sub_id} spans {len(sources)} recordings")
    [source] = sources
    entry = next(e for e in plan["inputs"] if e["source_id"] == source)
    ranges = sorted({(r["paragraph_key"], r["start"], r["end"], r["text"])
                     for g in groups for r in g["source_ranges"]}, key=lambda r: (r[1], r[2]))
    pieces = [{"id": f"U{i:03d}", "source_paragraph_key": key, "start": start, "end": end, "text": text}
              for i, (key, start, end, text) in enumerate(ranges, 1)]
    selection = {
        "schema_version": "chapter_exposition_decisions_v1", "passage": passage, "lecture": entry["lecture"],
        "source_id": source, "transcript_file": f"{entry['lecture']}.json", "transcript_sha256": entry["source_sha256"],
        "subunit": {"id": sub_id, "title": sub["title"], "unit": unit_passage, "group_keys": sub["group_keys"]},
        "pieces": pieces,
        "decisions": [{"id": p["id"], "keep": True, "verses": [unit_passage], "kind": "釋經",
                       "reason": "本聆聽子單元的完整論證"} for p in pieces],
        "claims_by_piece": {},
    }
    return entry["lecture"], selection


def _client(model: str, calls: Path, *, allowed: int = 1, reasoning_effort: str = "high"):
    from backend.pipeline.chapter_slide_claims import RecordedClient
    client = (
        chapter_exposition.chapter_client(model, reasoning_effort=reasoning_effort)
        if reasoning_effort != "high"
        else chapter_exposition.chapter_client(model)
    )
    return RecordedClient(client, calls, once=True, allowed=allowed)


def _previous_full_answer(previous: Path, slides_path: Path) -> dict:
    """Reconstruct the full writer-level answer from `slides_record` (`raw_slides` + `raw_argument_bindings`)."""
    record = json.loads(slides_path.read_text(encoding="utf-8"))
    if isinstance(record.get("raw_slides"), list) and record["raw_slides"]:
        answer: dict = {"slides": record["raw_slides"]}
        bkey = chapter_slide_arguments.BINDINGS_KEY
        if bkey in record:
            answer[bkey] = record.get(chapter_slide_arguments.RAW_BINDINGS_KEY, record[bkey])
        return answer
    answers = sorted((previous / "calls").glob("*/answer.json"), key=lambda p: (p.stat().st_mtime, str(p)))
    return json.loads(answers[-1].read_text(encoding="utf-8"))


def revision_plan(previous: Path, passage: str) -> tuple[str | None, dict | None]:
    """Build either a compact local-patch revision plan (for large units) or a full-unit revision suffix."""
    answers = sorted((previous / "calls").glob("*/answer.json"), key=lambda p: (p.stat().st_mtime, str(p)))
    repairs = chapter_slides.REPAIRS if (previous / "claims-context.json").exists() and json.loads((previous / "claims-context.json").read_text()).get("unit_mode") else chapter_slides.SUBUNIT_REPAIRS
    if not 1 <= len(answers) <= 1 + repairs:
        raise ValueError("The previous run must hold a recorded writer answer")
    slides_path = next(p for p in sorted((previous / "data" / "chapter_slides" / passage).glob("*.json"))
                       if p.name.count(".") == 1)
    selection_path = previous / "data" / "chapter_exposition" / passage / slides_path.name
    receipt_path = previous / "round1.semantic-eval.json"
    found = chapter_slide_eval.semantic_eval_problems(
        slides_path, selection_path, receipt_path, allow_published_policy=True)
    if not found:
        raise ValueError("The previous run passed; there is nothing to revise")

    previous_answer = _previous_full_answer(previous, slides_path)
    prev_slides = previous_answer.get("slides") or []
    slide_firsts = [s.get("first") for s in prev_slides if isinstance(s, dict) and s.get("first")]
    slide_set = set(slide_firsts)

    # Identify exact target slides from the previous receipt's failed checks.
    target_set: set[str] = set()
    all_mapped = True
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        for chk in receipt.get("checks") or []:
            if not chk.get("passed"):
                sid = chk.get("slide")
                if sid in slide_set:
                    target_set.add(sid)
                else:
                    all_mapped = False
    except (OSError, ValueError, TypeError):
        all_mapped = False

    # Also verify every problem line maps to a known slide (leading slide ID; ignore prose sentence mentions).
    for line in found:
        m = re.match(r"^(S\d{4,})\b", line.strip())
        if not m or m.group(1) not in slide_set:
            all_mapped = False
        else:
            target_set.add(m.group(1))

    if (
        all_mapped
        and len(prev_slides) >= chapter_slides.PATCH_MIN_SLIDES
        and 1 <= len(target_set) <= len(prev_slides) // 2
    ):
        idx_by_first = {s["first"]: i for i, s in enumerate(prev_slides)}
        sorted_targets = sorted(target_set, key=lambda fid: idx_by_first[fid])
        ctx_indices: set[int] = set()
        for fid in sorted_targets:
            i = idx_by_first[fid]
            if i > 0:
                ctx_indices.add(i - 1)
            if i + 1 < len(prev_slides):
                ctx_indices.add(i + 1)
        target_slides_json = [prev_slides[idx_by_first[fid]] for fid in sorted_targets]
        context_slides_json = [
            prev_slides[i] for i in sorted(ctx_indices) if prev_slides[i]["first"] not in target_set
        ]
        bkey = chapter_slide_arguments.BINDINGS_KEY
        bindings_note = ""
        if bkey in previous_answer:
            bindings_note = (
                f"\n\n目前的 {bkey}（若改動不影響某條論證綁定可不必重複交回，空陣列 [] 表示全部沿用）：\n"
                + json.dumps(previous_answer[bkey], ensure_ascii=False)
            )
        suffix = (
            "\n\n【局部定點修補模式】本單元共有 "
            + str(len(prev_slides))
            + " 張投影片，只需修補以下指定張數，其餘投影片程式會自動原封不動保留。"
            + "\n待修補投影片（JSON）：\n"
            + json.dumps(target_slides_json, ensure_ascii=False)
            + ("\n\n相鄰前後張（唯讀上下文，切勿放進 patched_slides）：\n"
               + json.dumps(context_slides_json, ensure_ascii=False) if context_slides_json else "")
            + bindings_note
            + "\n\n獨立評審與程式核對指出下面的意見。請**只將修改後的這幾張投影片**交回至 patched_slides（保留原 first 句號，或僅在本張原本的句號範圍內拆分），切勿交回未列出的其他投影片；"
              "若意見指出某處經文遺漏或顯示句號錯配，可在 scriptures 該項填入 sentence（須落在本張句號範圍內，例如 {\"ref\": \"使徒行傳 8:1\", \"sentence\": \"S0108\"}），"
              "程式會直接尊重你指定的句號，不再覆寫或刪除；"
              "意見與原文不符時原樣交回該張：\n"
            + "\n".join(f"- {line}" for line in found)
        )
        return None, {
            "previous_answer": previous_answer,
            "target_slides": sorted_targets,
            "prompt_suffix": suffix,
        }

    # Fallback to full-unit revision for small units or broad/global problems.
    full_suffix = (
        "\n\n上一份投影片（JSON）：\n"
        + json.dumps(previous_answer, ensure_ascii=False)
        + "\n\n獨立評審與程式核對指出下面的意見。請整份交回，只改這些意見指出的地方，其他照舊；"
          "若意見指出某處經文遺漏或顯示句號錯配，可在 scriptures 該項填入 sentence（須落在本張句號範圍內，例如 {\"ref\": \"使徒行傳 8:1\", \"sentence\": \"S0108\"}），"
          "程式會直接尊重你指定的句號，不再覆寫或刪除；"
          "意見與原文不符時保留原樣：\n"
        + "\n".join(f"- {line}" for line in found)
    )
    return full_suffix, None


def revision_request(previous: Path, passage: str) -> str:
    """The one revision round of a unit that the independent review stopped.

    The writer gets its own answer and the review's findings and changes only what they name;
    the original run directory, its receipt and its verdict stay as they are. The revision is
    written and fully reviewed again in a new directory (one review per revision)."""
    answers = sorted((previous / "calls").glob("*/answer.json"), key=lambda p: (p.stat().st_mtime, str(p)))
    repairs = chapter_slides.REPAIRS if (previous / "claims-context.json").exists() and json.loads((previous / "claims-context.json").read_text()).get("unit_mode") else chapter_slides.SUBUNIT_REPAIRS
    if not 1 <= len(answers) <= 1 + repairs:
        raise ValueError("The previous run must hold a recorded writer answer")
    slides_path = next(p for p in sorted((previous / "data" / "chapter_slides" / passage).glob("*.json"))
                       if p.name.count(".") == 1)
    selection_path = previous / "data" / "chapter_exposition" / passage / slides_path.name
    found = chapter_slide_eval.semantic_eval_problems(
        slides_path, selection_path, previous / "round1.semantic-eval.json", allow_published_policy=True)
    if not found:
        raise ValueError("The previous run passed; there is nothing to revise")
    previous_answer = _previous_full_answer(previous, slides_path)
    return ("\n\n上一份投影片（JSON）：\n" + json.dumps(previous_answer, ensure_ascii=False)
            + "\n\n獨立評審與程式核對指出下面的意見。請整份交回，只改這些意見指出的地方，其他照舊；"
              "若意見指出某處經文遺漏或顯示句號錯配，可在 scriptures 該項填入 sentence（須落在本張句號範圍內，例如 {\"ref\": \"使徒行傳 8:1\", \"sentence\": \"S0108\"}），"
              "程式會直接尊重你指定的句號，不再覆寫或刪除；"
              "意見與原文不符時保留原樣：\n" + "\n".join(f"- {line}" for line in found))


def run(data_root: Path, passage: str, sub_id: str, out: Path, *, conn=None,
        opus_api_spend_root: Path | None = None, prepared: tuple[dict, dict] | None = None,
        revise_from: Path | None = None, review_model: str = REVIEW_MODEL,
        slide_reasoning_effort: str = "high") -> dict:
    """Generate and review one sub-unit's slides in `out`."""
    from backend.pipeline.chapter_slide_claims import compile_instance_context, validate_context

    chapter = resolve_chapter(passage)
    if prepared is None:
        plan = json.loads(plan_path(data_root, passage).read_text())
        lecture, selection = subunit_selection(plan, passage, sub_id)
        entry = next(e for e in plan["inputs"] if e["lecture"] == lecture)
    else:
        selection, prepared_context = prepared
        lecture = selection["lecture"]
        if selection["subunit"]["id"] != sub_id or selection["passage"] != passage:
            raise ValueError("Prepared selection belongs to a different sub-unit")
        if prepared_context.get("scope") != "subunit":
            raise ValueError("Prepared context requires subunit scope")
    data = out / "data"
    selection_path = chapter_exposition.record_path(data, passage, lecture)
    selection_path.parent.mkdir(parents=True, exist_ok=True)
    if not selection_path.exists():
        selection_path.write_text(json.dumps(selection, ensure_ascii=False, indent=1))
    elif json.loads(selection_path.read_text()) != selection:
        raise ValueError(f"{out} holds a different selection for {sub_id}; use a new directory")
    if prepared is not None:
        validate_context(prepared_context, passage, lecture, selection,
                         chapter_exposition.file_sha256(selection_path))
    context_path = out / "claims-context.json"
    revision = None
    patch_revision = None
    if revise_from is not None:
        # Same outline, plan and diagram spans as the run being revised; only the slides are rewritten.
        revision, patch_revision = revision_plan(revise_from, passage)
        if not context_path.exists():
            shutil.copy2(revise_from / "claims-context.json", context_path)
    slides_path = chapter_slides.record_path(data, passage, lecture)
    if context_path.exists():
        context = json.loads(context_path.read_text())
        if prepared is not None:
            ignored = {chapter_slide_arguments.PLAN_KEY}
            if "diagram_spans" not in prepared_context:
                ignored.add("diagram_spans")
            original = {k: v for k, v in context.items() if k not in ignored}
            if original != prepared_context:
                raise ValueError(f"{out} holds a different outline for {sub_id}")
    elif prepared is not None:
        context = dict(prepared_context)
    else:
        context = compile_instance_context(passage, lecture, data_base_dir=data, conn=conn,
                                           change_set_id=entry["changeset"])
        context["scope"] = "subunit"
    if not slides_path.exists() and "diagram_spans" not in context:
        lines = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
        spans, issues = chapter_slide_diagram_timing.plan_record(context, lines, out / "diagram-plan")
        if issues:
            return {"sub_unit": sub_id, "status": "unresolved", "rounds": 0, "problems": issues}
        context["diagram_spans"] = spans
    if not slides_path.exists():
        if chapter_slide_arguments.PLAN_KEY not in context:
            lines = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
            planner = _client(SLIDE_MODEL, out / "argument-plan")
            context[chapter_slide_arguments.PLAN_KEY] = chapter_slide_arguments.plan(context, lines, planner)
        temp = context_path.with_suffix(".tmp")
        temp.write_text(json.dumps(context, ensure_ascii=False, indent=1))
        temp.replace(context_path)
    if not slides_path.exists():
        repairs = chapter_slides.REPAIRS if context.get("unit_mode") else chapter_slides.SUBUNIT_REPAIRS
        client = _client(SLIDE_MODEL, out / "calls", allowed=1 + repairs, reasoning_effort=slide_reasoning_effort)
        made = chapter_slides.decide(chapter, lecture, data_base_dir=data, client=client, force=True,
                                     claim_context=context, revision=revision, patch_revision=patch_revision)
        if made["status"] != "saved":
            return {"sub_unit": sub_id, "status": "generation_rejected", "problems": made.get("problems")}
    transport = ".opus-api" if opus_api_spend_root is not None else ""
    receipt = out / f"round1{transport}.semantic-eval.json"
    if not receipt.exists():
        diagram_problems = chapter_slide_diagram_timing.check_record(slides_path, selection_path, out / "diagram-timing")
        if diagram_problems:
            return {"sub_unit": sub_id, "status": "unresolved", "rounds": 0, "problems": diagram_problems}
        chapter_slide_point_timing.prepare_record(slides_path, selection_path, out / "point-timing")
        prev_receipt = (revise_from / f"round1{transport}.semantic-eval.json") if revise_from is not None else None
        chapter_slide_eval.run_semantic_eval(slides_path, selection_path, receipt, review_model,
                                             opus_api_spend_root=opus_api_spend_root,
                                             previous_receipt_path=prev_receipt)
    problems = chapter_slide_eval.semantic_eval_problems(slides_path, selection_path, receipt)
    if problems:
        return {"sub_unit": sub_id, "status": "unresolved", "rounds": 0, "problems": problems}
    return {"sub_unit": sub_id, "status": "passed", "rounds": 0, "receipt": str(receipt),
            **({"timing_notes": notes} if (notes := branch_timing_notes(slides_path, selection_path)) else {})}


def branch_timing_notes(slides_path: Path, selection_path: Path) -> list[str]:
    """Where a branch of his argument starts and the screen waits more than 15 seconds."""
    from backend.pipeline.chapter_slide_cases import cases_for, check_cases

    record = json.loads(slides_path.read_text())
    lines = chapter_slides.sentences(chapter_slides.kept_pieces(json.loads(selection_path.read_text())))
    notes: list[str] = []
    check_cases(record["slides"], cases_for(record["lecture"], context=record.get("claim_context")),
                lines, partial=True, notes=notes)
    for slide in record["slides"]:
        anchors = [point["sentence"] for point in slide.get("points", [])]
        if len(anchors) != len(set(anchors)):
            notes.append(f"{slide['first']}：有兩條要點綁在同一句，可核對是否該合成一條。")
    return notes


def stage(out: Path, data_root: Path, passage: str) -> str:
    """Copy a passing sub-unit into a new reviewed bundle; returns the bundle id."""
    result = json.loads((out / "result.json").read_text())
    if result["status"] != "passed":
        raise ValueError(f"{result['sub_unit']} has not passed review")
    selection_path = next((out / "data" / "chapter_exposition" / passage).glob("*.json"))
    lecture = selection_path.stem
    slides_path = chapter_slides.record_path(out / "data", passage, lecture)
    receipt = Path(result["receipt"])
    if chapter_slide_eval.semantic_eval_problems(slides_path, selection_path, receipt):
        raise ValueError("Review no longer matches these slides")
    bundle = hashlib.sha256(slides_path.read_bytes()).hexdigest()
    target = data_root / "chapter_exposition" / passage / "unit-supplements" / bundle
    target.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(selection_path, target / f"{lecture}.selection.json")
    shutil.copyfile(slides_path, target / f"{lecture}.slides.json")
    shutil.copyfile(receipt, target / f"{lecture}.semantic-eval.json")
    return bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("passage", choices=sorted(CHAPTERS))
    parser.add_argument("sub_unit", help="listening plan sub-unit id, e.g. 1.1")
    parser.add_argument("--out", type=Path, required=True, help="run directory for this sub-unit")
    parser.add_argument("--data-dir", type=Path, help="where the listening plan lives (read only)")
    parser.add_argument("--series-dir", type=Path, help="series argument directory for the supplied unit ID")
    parser.add_argument("--recording", help="source ID when the series unit spans multiple recordings")
    parser.add_argument("--unit-mode", action="store_true",
                        help="compile and generate a multi-recording series unit as one unified unit")
    parser.add_argument("--opus-api-spend-root", type=Path, help="Use the billed Opus API for Eval")
    parser.add_argument("--review-model", default=REVIEW_MODEL,
                        help="Reviewer model for semantic Eval (e.g. gemini-4-neon-high or claude-opus-5-5)")
    parser.add_argument("--revise-from", type=Path,
                        help="the --out of a run the review stopped: write its one revision here")
    args = parser.parse_args()
    from backend.api.config import DATA_BASE_PATH
    data_root = args.data_dir or Path(DATA_BASE_PATH)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.series_dir:
        from backend.pipeline.chapter_series_slide_input import compile_unit

        prepared = compile_unit(args.series_dir, args.sub_unit, args.passage,
                                source_id=args.recording, unit_mode=args.unit_mode)
        result = run(data_root, args.passage, args.sub_unit, args.out, prepared=prepared,
                     opus_api_spend_root=args.opus_api_spend_root, revise_from=args.revise_from,
                     review_model=args.review_model)
    else:
        import psycopg
        from backend.pipeline.argument_review import database_url

        if args.recording:
            parser.error("--recording requires --series-dir")
        with psycopg.connect(database_url()) as conn:
            result = run(data_root, args.passage, args.sub_unit, args.out, conn=conn,
                         opus_api_spend_root=args.opus_api_spend_root, review_model=args.review_model)
    (args.out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
