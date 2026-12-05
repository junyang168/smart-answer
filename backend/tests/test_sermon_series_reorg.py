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
