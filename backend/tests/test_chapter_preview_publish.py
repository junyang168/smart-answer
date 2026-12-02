import json

import pytest

from backend.pipeline import chapter_preview_publish as pub


def test_series_release_is_atomic_idempotent_and_keeps_preview_playback(tmp_path, monkeypatch):
    data = tmp_path / "web/data"
    spec = data / "unit_argument_series/series/segmentation.json"
    spec.parent.mkdir(parents=True)
    units = [{"unit_id": uid, "passage": "太8", "ranges": ["L1-S1"]} for uid in ("U01", "U02")]
    spec.write_text(json.dumps({"series": "三", "sources": [{"lecture": "L1", "source_id": "lecture"}],
                                "units": units}))
    root = pub.preview_root(data)
    root.mkdir()

    def stage(uid, title, files=None):
        row = {"source_id": "lecture", "transcript_id": "lecture", "slides": [{"title": title}],
               "media_url": "audio", "stretches": [{"start": 2, "end": 4}]}
        obj = {"sub_unit": uid, "title": title, "source": "紐約靈命進深會", "chapter": "mat-8-1-34",
               "files": {"semantic-eval": "sha"} if files is None else files,
               "playback": {"selection_preview": True, "sections": [{"sermons": [row]}]}}
        v = pub.digest(obj)
        (root / (v + ".json")).write_text(json.dumps({**obj, "version": v}))
        return v
    monkeypatch.setattr(pub, "reviewed_media", lambda *_: None)
    first = stage("U01", "引言")
    second = stage("U02", "三次醫治")
    both = {"U01": first, "U02": second}
    with pytest.raises(ValueError):
        pub.promote(data, "series", {**both, "U02": first}, whole=True, previous={}, apply=True)
    assert pub.catalog(data) == {}
    for _ in range(2):
        assert pub.promote(data, "series", both, whole=True, previous={}, apply=True) == 2
    updated = stage("U01", "引言新版")
    with pytest.raises(ValueError):
        pub.promote(data, "series", {"U01": updated}, whole=False, previous={}, apply=True)
    pub.promote(data, "series", {"U01": updated}, whole=False, previous={"U01": first}, apply=True)
    missing = stage("U02", "無驗收紀錄", {})
    with pytest.raises(ValueError, match="Eval"):
        pub.promote(data, "series", {"U02": missing}, whole=False, previous={"U02": second}, apply=True)
    assert pub.catalog(data)["series"]["U02"]["version"] == second
    for path in root.glob("*.json"):
        path.unlink()
    entries = pub.chapter_entries("mat-8-1-34", pub.catalog(data))
    index = pub.chapter_playback(data, "mat-8-1-34", entries, {"sections": [{"legacy": True}], "title": "既有"})
    assert [s["sermons"][0]["slides"][0]["title"] for s in index["sections"][:-1]] == ["引言新版", "三次醫治"]
    assert index["sections"][-1] == {"legacy": True}


def test_public_chapter_can_be_opened_from_the_release_without_a_catalog_sermon(tmp_path, monkeypatch):
    from backend.api import config, public_repository as repository
    from backend.pipeline import chapter_material, original_audio_index

    data = tmp_path / "web/data"
    dest = pub.preview_root(data) / "published"
    dest.mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_BASE_PATH", data)
    monkeypatch.setattr(chapter_material, "CHAPTERS", {})
    monkeypatch.setattr(original_audio_index, "passages", lambda: [])
    monkeypatch.setattr(repository, "notes_pages", lambda: {})
    source = "紐約靈命進深會"
    assert not repository.book_chapters([], "mat", [])["chapters"]
    (dest / "catalog.json").write_text(json.dumps({"series": {"U01": {
        "chapter": "mat-8-1-34", "source": source, "title": "三次醫治"}}}))
    row, = repository.book_chapters([], "mat", [])["chapters"]
    assert row["chapter"] == 8 and row["page"]["published_slides"]
    detail, = repository.chapter([], "mat", 8, [])["sources"]
    assert detail["name"] == source and detail["page"]["title"] == "三次醫治"
