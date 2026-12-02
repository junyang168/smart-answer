"""Prepare and stage reviewed study entries for a listening preview.

python -m backend.pipeline.scripture_study_publish DATA SERIES PREVIEW DIRECTORY --generate
python -m backend.pipeline.scripture_study_publish DATA SERIES PREVIEW DIRECTORY --reviewed SELECTION
"""
import argparse
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from backend.bible_study.cuv import chapter
from backend.bible_study.paths import load_env
from backend.pipeline.chapter_preview_publish import preview_root, published_section, snapshot
from backend.pipeline.chapter_slide_claims import RecordedClient
from backend.pipeline.scripture_study_entries import compile_passage, extract_entries
from backend.pipeline.series_unit_reader import _read_unit_from_db


def study_path(data, series, version):
    if not series or Path(series).name != series or series in (".", ".."):
        raise ValueError("Invalid series")
    if not re.fullmatch(r"[a-f0-9]{64}", version):
        raise ValueError("Invalid listening preview version")
    return preview_root(data) / "study" / series / (version + ".json")


def validate_chapter_sections(sections, verses):
    """Require a reviewed title and stable ID for every contiguous verse range."""
    next_verse = 1
    slugs = set()
    if not isinstance(sections, list):
        raise ValueError("查經經段目錄格式無效")
    for section in sections:
        if not isinstance(section, list) or len(section) != 4:
            raise ValueError("查經經段目錄格式無效")
        first, last, slug, title = section
        if (type(first) is not int or first != next_verse or type(last) is not int or last < first
                or not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]+", slug) or slug in slugs
                or not isinstance(title, str) or not title.strip()):
            raise ValueError("查經經段目錄須依序覆蓋經文，並有唯一識別與標題")
        slugs.add(slug)
        next_verse = last + 1
    if next_verse != len(verses) + 1:
        raise ValueError("查經經段目錄須涵蓋全章")


def require_chapter_sections(published, records, studies, pending):
    """Apply the public reader's layout precedence before switching the catalog."""
    bundled = Path(__file__).resolve().parents[2] / "web" / "private" / "scripture-study"
    books = {book["code"]: book["slug"] for book in json.loads((bundled / "books.json").read_text())}
    for code, number, audio_passage, verses in studies:
        filename = f"{books[code]}-{number}.json"
        for directory in (published / "study" / "chapters", bundled / "chapters"):
            path = directory / filename
            if path.is_file():
                validate_chapter_sections(json.loads(path.read_text()), verses)
                break
        else:
            manifest = bundled / filename
            if manifest.is_file():
                validate_chapter_sections(json.loads(manifest.read_text())["sections"], verses)
                continue
            layouts = [
                layout for units in records.values() for record in units.values()
                if record["chapter"] == audio_passage and "study" in record
                and (layout := (pending.get(record["study"]) or json.loads(
                    (published / "study" / (record["study"] + ".json")).read_text())).get("chapter_sections"))
            ]
            if not layouts or any(layout != layouts[0] for layout in layouts[1:]):
                raise ValueError("請先為這一章準備一份已核對的查經經段目錄")
            validate_chapter_sections(layouts[0], verses)


def compile_preview(data, series, version, *, reviewed=None, calls=None):
    """Use the same section IDs and immutable version as the public player."""
    study_path(data, series, version)
    obj = snapshot(preview_root(data) / (version + ".json"))
    passage, unit = obj["chapter"], obj["sub_unit"]
    book, number, first, last = passage.split("-")
    verses = chapter(book, int(number))
    graph = _read_unit_from_db(series, unit)
    if not graph:
        raise ValueError("Published argument unit unavailable")
    audio = {**obj["playback"], "passage": passage, "resume_version": version,
             "sections": [published_section(section, passage, series, unit, index, version, obj["title"])
                          for index, section in enumerate(obj["playback"]["sections"])]}
    scope = {"series": series, "unit": unit, "unit_revision": graph["change_set_id"],
             "audio_passage": passage, "book": book.upper(), "chapter": int(number),
             "first_verse": int(first), "last_verse": int(last), "title": obj["title"],
             "slug": f"{book}-{number}"}
    if reviewed is not None:
        if reviewed.get("rejected_entries"):
            raise ValueError("Resolve or remove rejected candidates in the reviewed selection")
        if any(reviewed.get(key) != val for key, val in scope.items()) or reviewed.get("index_version") != version:
            raise ValueError("Reviewed study selection belongs to another source version")
        if "chapter_sections" in reviewed:
            validate_chapter_sections(reviewed["chapter_sections"], verses)
        selection = reviewed
    else:
        from backend.pipeline.chapter_exposition import chapter_client
        client = RecordedClient(chapter_client("gpt-6.1-sol"), calls, once=True)
        selection = extract_entries(scope, graph, audio, verses, client)
    compiled = compile_passage(selection, graph, audio, verses, candidate=reviewed is None)
    return {**compiled, "text": verses}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, ensure_ascii=False)
    Path(stream.name).replace(path)


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("series")
    parser.add_argument("version")
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", action="store_true")
    mode.add_argument("--reviewed", type=Path)
    args = parser.parse_args()
    if args.reviewed:
        selection = json.loads(args.reviewed.read_text())
        compile_preview(args.data, args.series, args.version, reviewed=selection)
        write_json(study_path(args.data, args.series, args.version), selection)
    else:
        candidate = compile_preview(args.data, args.series, args.version, calls=args.directory / "model-call")
        write_json(args.directory / "candidate.json", candidate)


if __name__ == "__main__":
    main()
