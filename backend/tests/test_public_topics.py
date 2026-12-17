from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.api import public_topics


def _setup_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_root = tmp_path / "data"
    pub_dir = tmp_path / "previews" / "published"
    pub_dir.mkdir(parents=True)
    monkeypatch.setattr(public_topics, "preview_root", lambda _d: tmp_path / "previews")

    ver1 = "a" * 64
    ver2 = "b" * 64
    ver3 = "c" * 64
    sid = "專題講論：神的國與永生"

    (pub_dir / "catalog.json").write_text(
        json.dumps(
            {
                sid: {
                    "U01": {"version": ver1, "chapter": "mat-4-1-25", "title": "天國與神國同義", "passage": "太4:17", "source": "Ruxin"},
                    "U09": {"version": ver2, "chapter": "mat-4-1-25", "title": "神作王掌權", "passage": "詩145:13", "source": "Ruxin"},
                    "U24": {"version": ver3, "chapter": "mat-11-1-30", "title": "天國與天堂之別", "passage": "太11:7-13", "source": "Ruxin"},
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (pub_dir / f"{ver3}.json").write_text(
        json.dumps(
            {
                "version": ver3,
                "playback": {
                    "sections": [
                        {
                            "passage": "mat-11-1-30-unit-U24",
                            "label": "U24 天國與天堂之別",
                            "sermons": [{"source_id": "2019-09-15 施洗约翰与耶稣mp4", "stretches": [{"start": 900, "end": 1800}]}],
                        }
                    ]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    t_dir = data_root / "unit_argument_series" / sid / "themes"
    (t_dir / "T1").mkdir(parents=True)
    (t_dir / "themes.json").write_text(
        json.dumps(
            {
                "themes": [
                    {
                        "id": "T1",
                        "question": {"ref": "U01/Q001", "source": "unit_question", "statement": "到底神的國是什麼意思？", "at": ["U01#2"]},
                        "members": [
                            {"unit": "U09", "part": "神作王掌權", "verdict": "holds", "at": ["U09#54"]},
                            {"unit": "U24", "part": "區分天國與天堂", "verdict": "holds", "at": ["U24#97"]},
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (t_dir / "T1" / "series-argument.json").write_text(
        json.dumps(
            {
                "question": {"statement": "到底神的國是什麼意思？", "at": ["U01#2"]},
                "series_claims": {
                    "A1": {"kind": "answer", "statement": "神的國就是神作王。", "existing_claim": "U09/C001", "at": ["U09#54"]},
                    "R4": {"kind": "refutation", "statement": "天堂和天國不同。", "existing_claim": "U24/C012", "at": ["U24#97"]},
                },
                "unit_claims": {
                    "U09/C003": {"statement": "得國是得到作王的權柄。", "at": ["U09#46"]},
                },
                "edges": [
                    {
                        "from_id": "U09/C003",
                        "to_id": "A1",
                        "relation": "supports",
                        "reason": "糾正譯法支持神國指王權。",
                        "attribution": "explicit",
                        "at": ["U09#46"],
                    }
                ],
                "sentences": {
                    "U01#2": {"unit": "U01", "source_id": "2019-4-4 神的國", "start_ms": 2600, "text": "到底神的國是什麼意思？"},
                    "U09#46": {"unit": "U09", "source_id": "2019-4-5 神的國", "start_ms": 45200, "text": "得國就是得王權。"},
                    "U09#54": {"unit": "U09", "source_id": "2019-4-5 神的國", "start_ms": 62000, "text": "神的國就是神作王。"},
                    "U24#97": {"unit": "U24", "source_id": "2019-09-15 施洗约翰与耶稣mp4", "start_ms": 1680000, "text": "天國的範圍比天堂更廣。"},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return data_root


def test_build_topics_index_and_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _setup_fixture(tmp_path, monkeypatch)

    index = public_topics.build_topics_index(data_root)
    assert len(index["topics"]) == 1
    assert index["topics"][0]["slug"] == "kingdom-and-eternal-life"
    assert index["topics"][0]["unit_count"] == 3
    assert index["topics"][0]["theme_count"] == 1
    assert index["topics"][0]["sample_questions"] == ["到底神的國是什麼意思？"]

    detail = public_topics.build_topic_detail(data_root, "kingdom-and-eternal-life")
    assert detail["unit_count"] == 3
    assert len(detail["themes"]) == 1
    t1 = detail["themes"][0]
    assert t1["question"]["source_label"] == "教授原問"
    assert t1["answers"][0]["jump"]["unit_id"] == "U09"
    assert t1["answers"][0]["jump"]["at"] == 62.0
    assert t1["answers"][0]["supports"][0]["attribution_label"] == "教授明言連結"
    assert t1["refutations"][0]["jump"]["at"] == 1680.0
    assert t1["refutations"][0]["jump"]["quote"] == "天國的範圍比天堂更廣。"
    # U01 was not in T1 members, so it appears in units_without_theme fallback
    assert [u["unit_id"] for u in detail["units_without_theme"]] == ["U01"]


def test_playback_and_not_found_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _setup_fixture(tmp_path, monkeypatch)

    pb = public_topics.load_topic_unit_playback(data_root, "kingdom-and-eternal-life", "U24")
    assert pb["unit_id"] == "U24"
    assert pb["index"]["sections"][0]["passage"] == "mat-11-1-30-unit-U24"

    with pytest.raises(HTTPException) as exc:
        public_topics.build_topic_detail(data_root, "nonexistent-slug")
    assert exc.value.status_code == 404

    with pytest.raises(HTTPException) as exc2:
        public_topics.load_topic_unit_playback(data_root, "kingdom-and-eternal-life", "../bad")
    assert exc2.value.status_code == 404
