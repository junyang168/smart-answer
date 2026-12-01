"""Compile one saved series argument unit into ordered slide-generation inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from itertools import groupby
from pathlib import Path
import re

from backend.pipeline.source_projection import project_script


def _compile_recording(rows, projection, source_id, passage, unit_id, title, source_sha):
    pieces = []
    positions = {}
    previous = (0, 0)
    for paragraph, entries in groupby(rows, key=lambda item: item[1]["paragraph"]):
        match = re.fullmatch(r"S(\d{4,})", paragraph)
        index = int(match[1]) if match else 0
        if not 1 <= index <= len(projection.spoken_rows) or index <= previous[0]:
            raise ValueError(f"Unknown or unordered paragraph: {source_id}/{paragraph}")
        raw = projection.spoken_rows[index - 1]
        start, end = raw.get("start_time"), raw.get("end_time")
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)) or not 0 <= start < end:
            raise ValueError(f"Missing source timing: {source_id}/{paragraph}")
        text = raw["text"]
        sentences = []
        last_offset = 0
        for position, sentence in entries:
            left, right = sentence["start"], sentence["end"]
            if not last_offset <= left < right <= len(text) or text[left:right] != sentence["text"]:
                raise ValueError(f"Source sentence changed: {source_id}/{sentence['sentence_id']}")
            positions[position] = f"S{len(positions) + 1:04d}"
            sentences.append({
                "start": start + (end - start) * left / len(text),
                "end": start + (end - start) * right / len(text),
                "text": sentence["text"],
            })
            last_offset = right
        if sentences[0]["start"] < previous[1]:
            raise ValueError(f"Overlapping source times: {source_id}/{paragraph}")
        previous = index, sentences[-1]["end"]
        pieces.append({
            "id": f"U{len(pieces) + 1:03d}",
            "source_paragraph_key": paragraph,
            "start": sentences[0]["start"],
            "end": sentences[-1]["end"],
            "text": "".join(s["text"] for s in sentences),
            "sentences": sentences,
        })
    selection = {
        "schema_version": "chapter_exposition_decisions_v1",
        "passage": passage, "lecture": source_id, "source_id": source_id,
        "transcript_file": f"{source_id}.json", "transcript_sha256": source_sha,
        "subunit": {"id": unit_id, "title": title, "unit": passage},
        "pieces": pieces,
        "decisions": [{"id": p["id"], "keep": True, "verses": [passage], "kind": "釋經"}
                      for p in pieces],
    }
    return {"source_id": source_id, "selection": selection, "sentence_positions": positions}


def compile_unit(series_dir: Path, unit_id: str, passage: str) -> dict:
    """Verify frozen sources and retain the whole graph across recording changes."""
    if not re.fullmatch(r"U\d+", unit_id):
        raise ValueError(f"Invalid unit ID: {unit_id}")
    segmentation = json.loads((series_dir / "segmentation.json").read_bytes())
    unit = next((item for item in segmentation["units"] if item["unit_id"] == unit_id), None)
    if unit is None:
        raise ValueError(f"Unknown unit: {unit_id}")
    saved = (series_dir / "units" / unit_id / "unit-argument.json").read_bytes()
    argument = json.loads(saved)
    sources = {row["source_id"]: row for row in segmentation["sources"]}
    expected = {row["source_id"]: row for row in argument["sources"]}
    parts = []
    seen = set()
    for source_id, entries in groupby(enumerate(argument["sentences"], 1), key=lambda item: item[1]["source_id"]):
        if source_id in seen or source_id not in sources or source_id not in expected:
            raise ValueError(f"Unknown or repeated recording run: {source_id}")
        seen.add(source_id)
        descriptor = sources[source_id]
        raw = Path(descriptor["file"]).read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if sha != descriptor["sha256"] or sha != expected[source_id]["file_sha256"]:
            raise ValueError(f"Bound source changed: {source_id}")
        payload = json.loads(raw)
        if "script" in payload:
            projection = project_script(payload["script"])
        else:
            from backend.pipeline.argument_source import project_argument_source

            projection = project_argument_source(payload)
        if projection.body_sha256 != expected[source_id]["body_sha256"]:
            raise ValueError(f"Bound source body changed: {source_id}")
        spoken = [entry for entry in entries if entry[1]["modality"] == "spoken"]
        if not spoken:
            raise ValueError(f"No spoken material: {source_id}")
        parts.append(_compile_recording(spoken, projection, source_id, passage, unit_id, unit["title"], sha))
    if seen != expected.keys() or not parts:
        raise ValueError(f"Missing recording in unit: {unit_id}")
    return {
        "schema_version": "chapter-series-slide-input.v1",
        "series_id": series_dir.name, "unit_id": unit_id, "title": unit["title"],
        "source_passage": unit["passage"], "argument_sha256": hashlib.sha256(saved).hexdigest(),
        "argument": argument, "parts": parts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series_dir", type=Path)
    parser.add_argument("unit")
    parser.add_argument("passage")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    packet = compile_unit(args.series_dir, args.unit, args.passage)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(packet, handle, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
