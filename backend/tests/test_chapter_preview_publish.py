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


def test_reviewed_study_and_listening_share_one_catalog_switch(tmp_path, monkeypatch):
    from backend.pipeline import scripture_study_publish as study

    data = tmp_path / "web/data"
    spec = data / "unit_argument_series/series/segmentation.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"series": "三", "sources": [{"lecture": "L1", "source_id": "lecture"}],
                                "units": [{"unit_id": "U01", "passage": "太17", "ranges": ["L1-S1"]}]}))
    root = pub.preview_root(data)
    root.mkdir()
    row = {"source_id": "lecture", "transcript_id": "lecture", "slides": [{"at": 2, "title": "解經"}],
           "media_url": "audio", "stretches": [{"start": 2, "end": 4}],
           "transcript": [{"at": 2, "end": 4, "text": "原句"}]}
    obj = {"sub_unit": "U01", "title": "解經", "source": "紐約靈命進深會", "chapter": "mat-17-1-27",
           "files": {"semantic-eval": "ok"}, "playback": {"selection_preview": True, "sections": [{"sermons": [row]}]}}
    version = pub.digest(obj)
    (root / (version + ".json")).write_text(json.dumps({**obj, "version": version}))
    monkeypatch.setattr(pub, "reviewed_media", lambda *_: None)
    monkeypatch.setattr(study, "chapter", lambda *_: {str(n): "經文" for n in range(1, 28)})
    graph = {"change_set_id": "rev", "sentences": [{"source_id": "lecture", "text": "原句", "sentence_id": "1"}],
             "nodes": {"C1": {"at": [1]}}}
    monkeypatch.setattr(study, "_read_unit_from_db", lambda *_: graph)
    selection = {"series": "series", "unit": "U01", "book": "MAT", "chapter": 17,
                 "audio_passage": obj["chapter"], "first_verse": 1, "last_verse": 27,
                 "title": obj["title"], "slug": "mat-17", "unit_revision": "rev", "index_version": version,
                 "entries": [{"id": "topic", "title": "一題", "intro": "", "verses": [1, 1], "nodes": ["C1"],
                              "positions": [1, 1], "section": "mat-17-1-27-series-U01", "extension_of": ""}]}
    staged = study.study_path(data, "series", version)
    study.write_json(staged, {**selection, "unit_revision": "old"})
    args = (data, "series", {"U01": version})
    with pytest.raises(ValueError, match="another source version"):
        pub.promote(*args, whole=True, previous={}, apply=True)
    assert pub.catalog(data) == {}
    study.write_json(staged, selection)
    with pytest.raises(ValueError, match="查經審閱版本已變更"):
        pub.promote(*args, whole=True, previous={}, expected_study={"U01": None}, apply=True)
    assert pub.catalog(data) == {}
    assert pub.inventory(data)[0]["units"][0]["choices"][0]["study_pending"] is True
    assert pub.promote(*args, whole=True, previous={}) == 1
    assert pub.catalog(data) == {}
    pub.promote(*args, whole=True, previous={}, apply=True)
    record = pub.catalog(data)["series"]["U01"]
    saved = json.loads((root / "published" / "study" / (record["study"] + ".json")).read_text())
    assert "chapter_sections" not in saved
    assert list(saved["text"]) == [str(n) for n in range(1, 28)]
    compiled, = saved["entries"]
    index = pub.chapter_playback(data, obj["chapter"], pub.chapter_entries(obj["chapter"], pub.catalog(data)))
    assert compiled["section"] == index["sections"][0]["passage"]
    assert saved["index_version"] == index["sections"][0]["study_version"]
    assert pub.inventory(data)[0]["units"][0]["choices"][0]["study_pending"] is False


def test_promote_accepts_unit_mode_semantic_eval_across_multiple_recordings(tmp_path, monkeypatch):
    data = tmp_path / "web/data"
    spec = data / "unit_argument_series/series/segmentation.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"series": "八", "sources": [{"lecture": "L1", "source_id": "l1"},
                                                            {"lecture": "L2", "source_id": "l2"}],
                                "units": [{"unit_id": "U02", "passage": "太24", "ranges": ["L1-S1", "L2-S1"]}]}))
    root = pub.preview_root(data)
    root.mkdir()
    sermons = [
        {"source_id": sid, "transcript_id": sid, "slides": [{"at": 2, "title": "解經"}],
         "media_url": "audio", "stretches": [{"start": 2, "end": 4}],
         "transcript": [{"at": 2, "end": 4, "text": "原句"}]}
        for sid in ("l1", "l2")
    ]
    base = {"sub_unit": "U02", "title": "再臨", "source": "紐約靈命進深會", "chapter": "mat-24-1-51",
            "playback": {"selection_preview": True, "sections": [{"sermons": sermons}]}}
    monkeypatch.setattr(pub, "reviewed_media", lambda *_: None)

    unified = {**base, "files": {"slides": "s", "selection": "sel", "semantic-eval": "ev"}}
    v_ok = pub.digest(unified)
    (root / (v_ok + ".json")).write_text(json.dumps({**unified, "version": v_ok}))
    assert pub.promote(data, "series", {"U02": v_ok}, whole=True, previous={}) == 1

    partial = {**base, "files": {"slides": "s", "selection": "sel", "semantic-eval-1": "ev1"}}
    v_bad = pub.digest(partial)
    (root / (v_bad + ".json")).write_text(json.dumps({**partial, "version": v_bad}))
    with pytest.raises(ValueError, match="Eval"):
        pub.promote(data, "series", {"U02": v_bad}, whole=True, previous={})


def test_inventory_skips_notes_series_without_audio_ranges(tmp_path):
    data = tmp_path / "web/data"
    notes_spec = data / "unit_argument_series/notes-matthew-01/segmentation.json"
    notes_spec.parent.mkdir(parents=True)
    notes_spec.write_text(json.dumps({
        "source_type": "notes",
        "series": "筆記系列",
        "sources": [{"lecture": "N1", "source_id": "馬太福音1"}],
        "units": [{"unit_id": "U01", "passage": "太 1", "block_indices": [0, 1]}],
    }))
    no_ranges_spec = data / "unit_argument_series/no-ranges-series/segmentation.json"
    no_ranges_spec.parent.mkdir(parents=True)
    no_ranges_spec.write_text(json.dumps({
        "series": "無音訊段落系列",
        "sources": [{"lecture": "N1", "source_id": "doc"}],
        "units": [{"unit_id": "U01", "passage": "太 1"}],
    }))
    audio_spec = data / "unit_argument_series/audio-series/segmentation.json"
    audio_spec.parent.mkdir(parents=True)
    audio_spec.write_text(json.dumps({
        "series": "羅馬書釋經（一）",
        "sources": [{"lecture": "L1", "source_id": "rom-1"}],
        "units": [{"unit_id": "U01", "passage": "羅 1", "ranges": ["L1-S1"]}],
    }))
    root = pub.preview_root(data)
    root.mkdir()
    row = {"source_id": "rom-1", "transcript_id": "rom-1", "slides": [{"title": "引論"}],
           "media_url": "audio", "stretches": [{"start": 1, "end": 3}]}
    obj = {"sub_unit": "U01", "title": "引論", "source": "Ruxin", "chapter": "rom-1-1-32",
           "files": {"semantic-eval": "sha"},
           "playback": {"selection_preview": True, "sections": [{"sermons": [row]}]}}
    v = pub.digest(obj)
    (root / (v + ".json")).write_text(json.dumps({**obj, "version": v}))

    inv = pub.inventory(data)
    assert [g["id"] for g in inv] == ["audio-series"]
    assert inv[0]["units"][0]["choices"][0]["version"] == v
    assert inv[0]["units"][0]["choices"][0]["source"] == "Ruxin"
