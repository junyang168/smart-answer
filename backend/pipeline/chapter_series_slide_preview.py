"""Stage one series unit's slides in the editor preview area.

The preview page (/admin/wang/slide-previews) plays a saved candidate with the public
listening player. The existing stager (`chapter_subunit_publish --preview`) needs a
listening plan, which a series unit (U01–U16 of segmentation.json) does not have.
This builds the same playback index straight from the unit's own run directory
(selection, slides and semantic-Eval receipt, as `chapter_subunit_slides` leaves them)
and writes only the preview file, outside the public data directory.

It publishes nothing: no listening pointer, plan or bundle is touched.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from backend.pipeline import chapter_exposition, chapter_preview_audio, chapter_listening_eval, chapter_slide_eval
from backend.pipeline import chapter_slides
from backend.pipeline import original_audio_index as audio
from backend.pipeline.chapter_listening_units import align_playback_intervals
from backend.pipeline.chapter_slide_claims import digest
from backend.pipeline.chapter_subunit_publish import preview_root, supersede_older_previews
from backend.pipeline.source_projection import LOCATOR_SPACE, project_script


def _transcript_path(data_root: Path, title: str) -> Path:
    for folder in audio.TRANSCRIPT_DIRS:
        candidate = data_root / folder / f"{title}.json"
        if candidate.is_file():
            return candidate
    return data_root / "script_published" / f"{title}.json"


def _ensure_media_available(data_root: Path, title: str) -> None:
    """Ensure web/video/<title>.mp3 exists from transcript_review playback.mp3 or source.{mp3,mp4,m4a,wav,mov}."""
    if not title or Path(title).name != title or title in (".", ".."):
        return
    if audio.media_file(data_root, title) is not None:
        return
    review_dir = data_root / "transcript_review" / title
    dest_dir = Path(data_root).parent / audio.MEDIA_DIR_NAME
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{title}.mp3"

    for mp3_name in ("playback.mp3", "source.mp3"):
        src = review_dir / mp3_name
        if src.is_file():
            if not dest.exists():
                try:
                    os.link(src, dest)
                except FileExistsError:
                    pass
                except OSError:
                    with tempfile.NamedTemporaryFile(dir=dest_dir, prefix=".media-", suffix=".mp3", delete=False) as tmp:
                        tmp_path = Path(tmp.name)
                    shutil.copy2(src, tmp_path)
                    os.replace(tmp_path, dest)
            try:
                os.chmod(dest, 0o644)
            except OSError:
                pass
            return

    for media_name in ("source.mp4", "source.m4a", "source.wav", "source.mov"):
        src = review_dir / media_name
        if src.is_file():
            ffmpeg = shutil.which("ffmpeg") or next(
                (p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if os.path.isfile(p) and os.access(p, os.X_OK)),
                None,
            )
            if not ffmpeg:
                return
            with tempfile.NamedTemporaryFile(dir=dest_dir, prefix=".media-", suffix=".mp3", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                subprocess.run(
                    [ffmpeg, "-y", "-i", str(src), "-vn", "-acodec", "libmp3lame", "-q:a", "4", str(tmp_path)],
                    check=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                os.replace(tmp_path, dest)
                try:
                    os.chmod(dest, 0o644)
                except OSError:
                    pass
            except (OSError, subprocess.CalledProcessError):
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return


def _recording(data_root: Path, title: str, source: str) -> dict:
    _ensure_media_available(data_root, title)
    transcript = _transcript_path(data_root, title)
    raw = json.loads(transcript.read_text())
    script = raw["script"] if isinstance(raw, dict) else raw
    projection = project_script(script)
    document = {"transcript_id": title, "title": title, "source_path": str(transcript),
                "locator_space": LOCATOR_SPACE, "source_body_sha256": projection.body_sha256}
    sermon = audio.Sermons(data_root).load(source, document)
    if not sermon or not sermon.get("media_url"):
        raise ValueError(f"Recording is unavailable: {title}")
    media = {k: sermon[k] for k in
             ["source_id", "transcript_id", "title", "media_kind", "media_url", "media_duration"]}
    return {"media": media, "retime": audio.retimer(sermon, data_root)}


def _row(data_root: Path, selection: dict, slides: dict) -> dict:
    recording = _recording(data_root, selection["lecture"], selection["source_id"])
    pieces = chapter_slides.kept_pieces(selection)
    lines = chapter_slides.sentences(pieces)
    timed = chapter_slides.placed(selection, slides)[1]
    stretches = []
    for line in lines:
        if stretches and abs(stretches[-1]["end"] - line["start"]) < .01:
            stretches[-1]["end"] = line["end"]
        else:
            stretches.append({"start": line["start"], "end": line["end"]})
    shown = audio._chapter_slides({"run": {"pieces": stretches}}, timed).get("run", [])
    if not shown:
        raise ValueError(f"No slides to preview for {selection['lecture']}")
    row = {**recording["media"], "stretches": stretches, "slides": shown, "judgements": [],
           "transcript": [{"at": l["start"], "end": l["end"], "text": l["text"]} for l in lines],
           "spoken": [], "readings": [], "original_language_events": []}
    return align_playback_intervals(audio._retimed(recording["retime"], row))


def _series_source(series_hint: str) -> str:
    lowered = series_hint.lower()
    if "nysc" in lowered:
        return "紐約靈命進深會"
    if "dallas" in lowered:
        return "達拉斯聖道教會"
    return "Ruxin"


def playback_index(data_root: Path, passage: str, unit_id: str, unit_title: str,
                   runs: list[tuple[dict, dict]], *, source: str = "紐約靈命進深會") -> dict:
    """One section for the unit; a unit that spans several recordings of the series plays
    them in order, one sermon per recording."""
    section = {"passage": f"{passage}-unit-{unit_id}", "unit_id": unit_id,
               "unit_label": f"{unit_id} · {unit_title}", "sub_unit_id": unit_id, "continued": False,
               "label": f"{unit_id} {unit_title}",
               "sermons": [_row(data_root, selection, slides) for selection, slides in runs]}
    from backend.api.scripture import format_chinese_reference

    index = {"schema_version": "wang_original_audio_index_v4", "passage": passage,
             "label": format_chinese_reference(passage), "source": source,
             "title": "單元投影片預覽", "sermons": [], "sections": [section],
             "missing_lectures": [], "selection_preview": True}
    index = chapter_preview_audio.project(index, data_root)
    return {**index, "sections": [s for s in index["sections"] if s.get("sub_unit_id") == unit_id]}


def _split_unit_by_source(selection: dict, slides: dict) -> list[tuple[dict, dict]]:
    """Split a unified multi-recording unit run into per-recording (selection, slides) pairs.

    Preserves 100% compatibility with `_row()` and `wang_original_audio_index_v4` playback.
    """
    sources = selection.get("sources") or []
    if not selection.get("unit_mode") or len(sources) <= 1:
        return [(selection, slides)]
    decisions_by_id = {d["id"]: d for d in selection["decisions"]}
    out: list[tuple[dict, dict]] = []
    for meta in sources:
        sid = meta["source_id"]
        first_s, last_s = meta["first_sentence"], meta["last_sentence"]
        offset = int(first_s[1:]) - 1

        def remap(sent_id: str) -> str:
            return f"S{int(sent_id[1:]) - offset:04d}"

        rec_pieces = [p for p in selection["pieces"] if p.get("source_id") == sid]
        if not rec_pieces:
            raise ValueError(f"Unit selection has no pieces for recording: {sid}")
        rec_sel = {
            **{k: v for k, v in selection.items() if k not in ("unit_mode", "sources")},
            "lecture": sid,
            "source_id": sid,
            "transcript_file": meta["transcript_file"],
            "transcript_sha256": meta["transcript_sha256"],
            "pieces": rec_pieces,
            "decisions": [decisions_by_id[p["id"]] for p in rec_pieces],
        }
        rec_slides = []
        for sl in slides["slides"]:
            if sl["first"] >= first_s and sl["last"] <= last_s:
                remapped = {
                    **sl,
                    "first": remap(sl["first"]),
                    "last": remap(sl["last"]),
                    "points": [{**pt, "sentence": remap(pt["sentence"])} for pt in sl.get("points", [])],
                    "scriptures": [{**sc, "sentence": remap(sc["sentence"])} for sc in sl.get("scriptures", [])],
                    **({"inline_notes": [{**n, "sentence": remap(n["sentence"])} for n in sl["inline_notes"]]}
                       if sl.get("inline_notes") else {}),
                }
                rec_slides.append(remapped)
            elif sl["first"] <= last_s and sl["last"] >= first_s:
                raise ValueError(f"Slide {sl['title']} ({sl['first']}..{sl['last']}) crosses recording boundary {sid}")
        if not rec_slides:
            raise ValueError(f"No slides assigned to recording in unit mode: {sid}")
        rec_adjustments = [
            {
                **adj,
                "slide": remap(adj["slide"]),
                **({"from": remap(adj["from"])} if adj.get("from") else {}),
                **({"to": remap(adj["to"])} if adj.get("to") else {}),
                **({"sentence": remap(adj["sentence"])} if adj.get("sentence") else {}),
            }
            for adj in (slides.get("point_timing_adjustments") or [])
            if first_s <= adj["slide"] <= last_s
        ]
        rec_diag_timing = None
        if slides.get("diagram_timing") is not None:
            rec_diag_timing = {
                remap(k): {**v, "sentence": remap(v["sentence"]) if v.get("sentence") else None}
                for k, v in slides["diagram_timing"].items()
                if first_s <= k <= last_s
            }
        rec_ctx = slides.get("claim_context") or {}
        if rec_ctx.get("claims"):
            remapped_claims = []
            for claim in rec_ctx["claims"]:
                remapped_claims.append({
                    **claim,
                    "stated": remap(claim["stated"]) if claim.get("stated") and first_s <= claim["stated"] <= last_s else "",
                    "evidence_steps": [
                        {
                            **step,
                            "anchors": [
                                {**a, "sentences": [remap(x) for x in a.get("sentences", []) if first_s <= x <= last_s]}
                                for a in step.get("anchors", [])
                            ],
                        }
                        for step in claim.get("evidence_steps", [])
                    ],
                })
            rec_ctx = {**rec_ctx, "claims": remapped_claims}
        rec_slide_doc = {
            **slides,
            "lecture": sid,
            "slides": rec_slides,
            "claim_context": rec_ctx,
            **({"point_timing_adjustments": rec_adjustments} if "point_timing_adjustments" in slides else {}),
            **({"diagram_timing": rec_diag_timing} if rec_diag_timing is not None else {}),
        }
        out.append((rec_sel, rec_slide_doc))
    return out


def stage(data_root: Path, passage: str, unit_id: str, run_dirs: list[Path], *, as_chapter: str | None = None) -> dict:
    """Write one preview file; return its page address and any playback problems.

    Supports both legacy per-lecture `run_dirs` (one per recording in playing order)
    and a single unified `unit_mode` run directory (split per recording at projection time)."""
    runs, files, titles = [], {}, []
    for number, run_dir in enumerate(run_dirs, 1):
        chapter = run_dir / "data"
        slides_path = next(p for p in sorted((chapter / "chapter_slides" / passage).glob("*.json"))
                           if p.name.count(".") == 1)
        selection_path = chapter / "chapter_exposition" / passage / slides_path.name
        receipt = run_dir / "round1.semantic-eval.json"
        if problems := chapter_slide_eval.semantic_eval_problems(
                slides_path, selection_path, receipt, allow_published_policy=True):
            raise ValueError(f"Unit slides did not pass semantic Eval: {problems}")
        selection, slides = json.loads(selection_path.read_text()), json.loads(slides_path.read_text())
        titles.append(selection.get("subunit", {}).get("title", unit_id))
        runs.extend(_split_unit_by_source(selection, slides))
        suffix = "" if len(run_dirs) == 1 else f"-{number}"
        files.update({f"{key}{suffix}": chapter_exposition.file_sha256(path) for key, path in
                      {"slides": slides_path, "selection": selection_path, "semantic-eval": receipt}.items()})
    unit_title = titles[0]
    # A unit that spans chapters is filed under the chapter the owner names (U01, 太4:23–9:35, sits
    # at the front of 太5, where the structure of chapters 5–9 is taught); the files stay where they are.
    shown = as_chapter or passage
    series_id = str((runs[0][0].get("subunit") or {}).get("series") or "").strip()
    series_hint = series_id or str(run_dirs[0])
    index = playback_index(data_root, shown, unit_id, unit_title, runs, source=_series_source(series_hint))
    from backend.api.scripture import format_chinese_reference

    snapshot = {"bundle": digest(files), "chapter": shown, "chapter_label": format_chinese_reference(shown),
                "sub_unit": unit_id, "title": unit_title, "source": index["source"], "files": files,
                "playback": {**index, "sections": index["sections"], "sermons": []}}
    if series_id:
        snapshot["series_id"] = series_id
    displayed = {"sections": index["sections"]}
    problems = (chapter_listening_eval.playback_alignment_problems(displayed)
                + chapter_listening_eval.diagram_index_problems(displayed, data_root=data_root))
    if problems:
        raise ValueError(f"Edited slide preview failed playback checks: {problems}")
    version = digest(snapshot)
    root = preview_root(data_root)
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".preview-", dir=root) as directory:
        staged = Path(directory) / "preview.json"
        staged.write_text(json.dumps({**snapshot, "version": version}, ensure_ascii=False))
        os.replace(staged, root / f"{version}.json")
    supersede_older_previews(
        root, chapter=shown, sub_unit=unit_id, source=index["source"],
        keep_version=version, series_id=series_id or None,
    )
    return {"status": "preview", "sub_unit": unit_id, "version": version, "recordings": len(runs),
            "href": f"/admin/wang/slide-previews?chapter={shown}&version={version}",
            "playback_problems": problems}


def main():
    from backend.api.config import DATA_BASE_PATH

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("passage")
    parser.add_argument("unit")
    parser.add_argument("run_dir", type=Path, nargs="+",
                        help="the --out directory of chapter_subunit_slides, one per recording in playing order")
    parser.add_argument("--data-dir", type=Path, default=Path(DATA_BASE_PATH))
    parser.add_argument("--as-chapter", help="file the unit under this chapter instead of the one it was run with")
    args = parser.parse_args()
    print(json.dumps(stage(args.data_dir, args.passage, args.unit, args.run_dir, as_chapter=args.as_chapter),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
