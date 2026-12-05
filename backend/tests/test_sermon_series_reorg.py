import json
from pathlib import Path

from backend.pipeline import sermon_series_reorg as R


def test_reorganize_preserves_matthew_and_fixes_interleaved_ruxin_john():
    current = [
        {"id": "2011 NYSC 專題：馬太福音釋經（二）", "title": "登山寶訓", "sermons": ["m1", "m2"]},
        {
            "id": "Ruxin 約翰福音釋經",
            "title": "約翰福音",
            "sermons": ["j_2010_04_a", "j_2010_11_a", "j_2010_04_b", "j_2010_11_b"],
        },
        {"id": "Ruxin 問答", "title": "問答", "sermons": ["qa1", "qa2"]},
    ]
    meta = [
        {"item": "j_2010_04_a", "deliver_date": "2010-04-02", "title": "A"},
        {"item": "j_2010_11_a", "deliver_date": "2010-11-26", "title": "B"},
        {"item": "j_2010_04_b", "deliver_date": "2010-04-03", "title": "C"},
        {"item": "j_2010_11_b", "deliver_date": "2010-11-27", "title": "D"},
    ]
    out = R.reorganize_series(current, meta)
    by_group = {}
    for e in out:
        by_group.setdefault(e["group"], []).append(e)

    assert [e["id"] for e in by_group["馬太福音"]] == ["2011 NYSC 專題：馬太福音釋經（二）"]
    assert by_group["馬太福音"][0]["sermons"] == ["m1", "m2"]
    assert len(by_group["約翰福音"]) == 2
    assert by_group["約翰福音"][0]["sermons"] == ["j_2010_04_a", "j_2010_04_b"]
    assert by_group["約翰福音"][1]["sermons"] == ["j_2010_11_a", "j_2010_11_b"]
    assert by_group["問答與雜題"][0]["independent_lectures"] is True


def test_reorganize_apply_writes_backup_and_is_atomic(tmp_path: Path):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "sermon_series.json").write_text(
        json.dumps([
            {"id": "得救與重生", "title": "得救與重生", "sermons": ["s1", "s2"]},
            {"id": "專題講論：雜題", "title": "雜題", "sermons": ["m1"]},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    (cfg / "sermon.json").write_text(json.dumps([]), encoding="utf-8")

    assert R.main(["--data-base-dir", str(tmp_path), "--apply"]) == 0
    backups = list(cfg.glob("sermon_series.json.bak-*"))
    assert len(backups) == 1
    updated = json.loads((cfg / "sermon_series.json").read_text(encoding="utf-8"))
    assert [e["group"] for e in updated] == ["專題講論", "問答與雜題"]
    assert updated[1]["independent_lectures"] is True


def test_series_unit_reader_merges_catalog_groups_and_pending_series(tmp_path: Path, monkeypatch):
    from backend.pipeline import series_unit_reader as reader

    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "sermon_series.json").write_text(
        json.dumps([
            {"id": "2011 NYSC 專題：馬太福音釋經（二）", "group": "馬太福音", "title": "登山寶訓", "sermons": ["a", "b"]},
            {"id": "Ruxin 問答", "group": "問答與雜題", "title": "問答", "sermons": ["q1", "q2", "q3"], "independent_lectures": True},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    seg_dir = tmp_path / "unit_argument_series" / "2011-nysc-matthew-2"
    (seg_dir / "units" / "U01").mkdir(parents=True)
    (seg_dir / "segmentation.json").write_text(
        json.dumps({
            "series": "2011 NYSC 專題：馬太福音釋經（二）",
            "sources": [{"lecture": "L1"}, {"lecture": "L2"}],
            "units": [{"unit_id": "U01"}],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (seg_dir / "units" / "U01" / "unit-argument.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(reader, "_loaded_unit_keys", lambda series_id=None: {("2011-nysc-matthew-2", "U01")})

    rows = reader.list_series(tmp_path)
    assert len(rows) == 2
    assert rows[0]["id"] == "2011-nysc-matthew-2"
    assert rows[0]["group"] == "馬太福音"
    assert rows[0]["status"] == "loaded"
    assert rows[0]["has_run"] is True
    assert rows[1]["group"] == "問答與雜題"
    assert rows[1]["status"] == "pending"
    assert rows[1]["has_run"] is False
    assert rows[1]["lecture_count"] == 3
    assert rows[1]["independent_lectures"] is True
