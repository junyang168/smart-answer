"""Prepare recording-level edited audio before admitting a series slide preview."""
import fcntl
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

from backend.pipeline import chapter_listening_cuts as cuts
from backend.pipeline.chapter_subunit_publish import preview_root
from backend.pipeline.chapter_slide_claims import digest

LOG = logging.getLogger(__name__)


PREVIEW_AUDIO_RECIPE = 2


def recording_edit(data: Path, title: str):
    if Path(title).name != title:
        raise ValueError("Invalid recording title")
    active = cuts.manifest(data, title)
    if active.exists():
        return cuts._load(data, title, active)
    transcript = cuts._transcript(data, title)
    if not transcript.is_file() or not cuts.deletion_marks(transcript):
        return None
    root = preview_root(data) / "audio"
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    manifest = cuts.manifest(root / "data", title)
    with (root / f"{title}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        proposed = cuts.suggest(data, title)
        if not proposed["decisions"]:
            return None
        from backend.pipeline.listening_cut_evidence import produce
        from backend.pipeline.listening_cut_gemini import review_in

        evidence = root / "evidence" / digest(proposed)
        report = evidence / "decisions.json"
        if not report.exists():
            produce(data, title, evidence, review_in(evidence))
        report_sha = cuts.file_sha(report)
        if manifest.exists() and json.loads(manifest.read_text()).get("preview_audio_recipe") == [PREVIEW_AUDIO_RECIPE, report_sha]:
            return cuts._load(data, title, manifest, preview=True)
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            stage = Path(scratch) / "data"
            edit = cuts.prepare(data, title, report, stage, preview=True)
            if edit["media"]:
                asset = Path(scratch) / "video" / edit["media"]
                video = data.parent / "video"
                with tempfile.TemporaryDirectory(dir=video) as install:
                    incoming = Path(install) / asset.name
                    shutil.copyfile(asset, incoming)
                    if cuts.file_sha(incoming) != edit["media_sha256"]:
                        raise ValueError("Preview audio copy changed")
                    os.replace(incoming, video / asset.name)
            prepared = cuts.manifest(stage, title)
            prepared.write_text(json.dumps({**edit, "preview_audio_recipe": [PREVIEW_AUDIO_RECIPE, report_sha]}, ensure_ascii=False))
            verified = cuts._load(data, title, prepared, preview=True)
            manifest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(prepared, manifest)
            return verified


def project(index, data):
    edits = {}
    sections = []
    for section in index["sections"]:
        rows = []
        for row in section["sermons"]:
            title = row["transcript_id"]
            if title not in edits:
                edits[title] = recording_edit(data, title)
            edit = edits[title]
            if edit:
                held = [
                    decision["interval"]
                    for decision in edit.get("decisions") or []
                    if decision.get("decision") == "hold"
                    and any(
                        span["start"] < decision["interval"][1] and decision["interval"][0] < span["end"]
                        for span in row["stretches"]
                    )
                ]
                if held:
                    # Owner decision (2026-12-09): safely keep unconfirmed hold boundaries uncut
                    # rather than blocking series staging/publication. Confirmed `skip` cuts still apply.
                    LOG.warning("%s: keeping %d held audio boundary interval(s) uncut: %s", title, len(held), held)
            if row.get("audio_revision"):
                if not edit or row["media_url"] != "/web/video/" + str(edit["media"]):
                    raise ValueError(f"{title}: restage slides against the updated recording")
                rows.append(row)
            elif edit and edit["excluded"]:
                projected = cuts._project_row(row, edit)
                if projected:
                    rows.append(projected)
            else:
                rows.append(row)
        if rows:
            sections.append({**section, "sermons": rows})
    result = {**index, "sections": sections}
    problems = cuts.playback_problems(result)
    if problems or not sections:
        raise ValueError(f"Edited preview cannot play: {problems or 'empty selection'}")
    return result


def refresh_snapshot(data, path):
    """Upgrade a saved series preview from its original playback index."""
    if path.parent.resolve() != preview_root(data).resolve():
        raise ValueError("Expected a saved preview in the staging directory")
    saved = json.loads(path.read_text())
    version = saved.pop("version")
    if version != digest(saved) or path.name != version + ".json":
        raise ValueError("Stored preview version changed")
    if not saved["playback"].get("selection_preview"):
        raise ValueError("Expected a series unit preview")
    archive = path.parent / "superseded"
    playback = saved["playback"]
    # Reproject an updated cut from the original clock, including points or
    # sentences clipped from a previous version.
    if any(row.get("audio_revision") for sec in playback["sections"] for row in sec["sermons"]):
        identity = ("sub_unit", "source", "chapter", "files")
        for previous in archive.glob("*.json"):
            old = json.loads(previous.read_text())
            checksum = old.pop("version")
            if previous.stem != checksum or digest(old) != checksum:
                raise ValueError("Archived preview version changed")
            if all(old[key] == saved[key] for key in identity) and not any(
                row.get("audio_revision") for sec in old["playback"]["sections"] for row in sec["sermons"]
            ):
                playback = old["playback"]
                break
    updated = project(playback, data)
    from backend.pipeline import chapter_listening_eval
    problems = (chapter_listening_eval.playback_alignment_problems(updated)
                + chapter_listening_eval.diagram_index_problems(updated))
    if problems:
        raise ValueError(problems)
    saved["playback"] = updated
    new_version = digest(saved)
    if new_version == version:
        return version
    archive.mkdir(mode=0o750, exist_ok=True)
    try:
        os.link(path, archive / path.name)
    except FileExistsError:
        if (archive / path.name).read_bytes() != path.read_bytes():
            raise ValueError("Archived preview version has different contents")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / "preview.json"
        candidate.write_text(json.dumps({**saved, "version": new_version}, ensure_ascii=False))
        os.replace(candidate, path.with_name(new_version + ".json"))
    path.unlink(missing_ok=True)
    return new_version


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Refresh audio on saved series previews.")
    parser.add_argument("data", type=Path)
    parser.add_argument("snapshots", type=Path, nargs="+")
    args = parser.parse_args()
    for snapshot in args.snapshots:
        print(snapshot.name, refresh_snapshot(args.data, snapshot), flush=True)
