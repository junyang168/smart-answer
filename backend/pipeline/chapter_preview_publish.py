"""Promote reviewed series playback snapshots with one atomic catalog switch."""
import argparse
import fcntl
import json
import os
import re
import tempfile
from contextlib import nullcontext
from pathlib import Path

from backend.pipeline.chapter_slide_claims import digest
from backend.pipeline.chapter_subunit_publish import preview_root


def catalog(data):
    path = preview_root(data) / "published" / "catalog.json"
    return json.loads(path.read_text()) if path.exists() else {}


def snapshot(path):
    obj = json.loads(path.read_text())
    version = obj.pop("version")
    if version != path.stem or digest(obj) != version:
        raise ValueError("預覽版本已變更")
    return obj


def inventory(data):
    root = preview_root(data)
    saved = catalog(data)
    previews = [(p.stem, snapshot(p)) for p in sorted(root.glob("*.json"))
                 if re.fullmatch(r"[a-f0-9]{64}", p.stem)]
    result = []
    for path in sorted((data / "unit_argument_series").glob("*/segmentation.json")):
        spec = json.loads(path.read_text())
        sid = path.parent.name
        lectures = {row["lecture"]: row["source_id"] for row in spec["sources"]}
        units = []
        for unit in spec["units"]:
            uid = unit["unit_id"]
            expected = list(dict.fromkeys(lectures[r.split("-")[0]] for r in unit["ranges"]))
            choices = []
            for version, obj in previews:
                if obj["sub_unit"] != uid or not obj["playback"].get("selection_preview"):
                    continue
                rows = [s for section in obj["playback"]["sections"] for s in section["sermons"]]
                if [s["source_id"] for s in rows] == expected:
                    choices.append({"version": version, "chapter": obj["chapter"], "title": obj["title"]})
            units.append({"id": uid, "choices": choices, "passage": unit["passage"],
                          "published": saved.get(sid, {}).get(uid, {}).get("version")})
        if any(u["choices"] for u in units):
            result.append({"id": sid, "title": spec["series"], "units": units})
    return result


def reviewed_media(data, title):
    from backend.pipeline import chapter_listening_cuts as cuts

    if Path(title).name != title:
        raise ValueError("無效的錄音名稱")
    for directory in (data, preview_root(data) / "audio" / "data"):
        path = cuts.manifest(directory, title)
        if path.is_file():
            edit = cuts._load(data, title, path, preview=True)
            return "/web/video/" + edit["media"] if edit["media"] else None
    if cuts.deletion_marks(cuts._transcript(data, title)) and cuts.suggest(data, title)["decisions"]:
        raise ValueError("錄音剪輯尚未完成，請更新預覽")
    if not cuts._source(data, title).is_file():
        raise ValueError("找不到錄音")
    return None


def promote(data, series, selected, *, whole, previous, apply=False):
    root = preview_root(data)
    dest = root / "published"
    if apply:
        dest.mkdir(mode=0o750, exist_ok=True)
    with ((dest / "catalog.lock").open("a") if apply else nullcontext()) as lock:
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        group = next((g for g in inventory(data) if g["id"] == series), None)
        if not group or not selected:
            raise ValueError("找不到待發布的系列")
        units = {u["id"]: u for u in group["units"]}
        if not set(selected) <= units.keys() or (whole and set(selected) != units.keys()):
            raise ValueError("系列單元不完整")
        records = catalog(data)
        entries = records.setdefault(series, {})
        media = {}
        for uid, version in selected.items():
            unit = units[uid]
            choice = next((c for c in unit["choices"] if c["version"] == version), None)
            if choice is None or unit["published"] not in (previous.get(uid), version):
                raise ValueError("版本已變更，請重新開啟審閱頁")
            obj = snapshot(root / (version + ".json"))
            sections = obj["playback"]["sections"]
            recording_count = sum(len(section["sermons"]) for section in sections)
            suffixes = [""] if recording_count == 1 else [f"-{n}" for n in range(1, recording_count + 1)]
            if not recording_count or any(not obj.get("files", {}).get("semantic-eval" + suffix)
                                          for suffix in suffixes):
                raise ValueError("預覽缺少已完成的 Eval 紀錄")
            for section in sections:
                for row in section["sermons"]:
                    if not row.get("slides") or not row.get("stretches"):
                        raise ValueError("投影片或播放範圍缺失")
                    title = row["transcript_id"]
                    if title not in media:
                        media[title] = reviewed_media(data, title)
                    expected = media[title]
                    if expected != (row["media_url"] if row.get("audio_revision") else None):
                        raise ValueError("錄音版本已變更，請更新預覽")
            entries[uid] = {**choice, "passage": unit["passage"], "source": obj["source"]}
            if apply:
                target = dest / (version + ".json")
                if not target.exists():
                    os.link(root / target.name, target)
                snapshot(target)
        if apply:
            with tempfile.TemporaryDirectory(dir=dest) as tmp:
                staged = Path(tmp) / "catalog.json"
                staged.write_text(json.dumps(records, ensure_ascii=False))
                os.replace(staged, dest / staged.name)
        return len(selected)


def chapter_entries(passage, records):
    return [(sid, uid, entry) for sid, units in sorted(records.items())
            for uid, entry in sorted(units.items()) if entry["chapter"] == passage]


def chapter_playback(data, passage, entries, previous=None):
    sections = []
    for sid, uid, entry in entries:
        obj = snapshot(preview_root(data) / "published" / (entry["version"] + ".json"))
        for index, section in enumerate(obj["playback"]["sections"]):
            key = f"{sid}-{uid}"
            section_id = f"{passage}-{key}" if index == 0 else f"{passage}-{key}-{index + 1}"
            sections.append({**section, "passage": section_id, "unit_id": key,
                             "label": entry["title"], "unit_label": entry["passage"] + " · " + entry["title"]})
    base = previous or obj["playback"]
    titles = [e["title"] for _, _, e in entries]
    if previous and previous.get("title"):
        titles.append(previous["title"])
    return {**base, "unit_navigation": True, "selection_preview": False, "title": "、".join(titles),
            "sections": sections + (previous["sections"] if previous else []),
            "resume_version": digest([base.get("resume_version"), entries])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--request")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    args.data = args.data.resolve()
    if args.request:
        request = json.loads(args.request)
        print(promote(args.data, request["series"], request["selected"], whole=request["whole"],
                      previous=request["previous"], apply=args.apply))
    else:
        print(json.dumps(inventory(args.data), ensure_ascii=False))
