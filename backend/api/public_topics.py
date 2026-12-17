"""專題講論公開導覽接口（三級漸進披露 + 同步 PPT 精準跳秒）。

設計規範見 `docs/wang-knowledge-platform/30-authoring/topical_presentation_guide_design_v1.md`。
僅讀取已發布於 `wang-slide-previews/published/catalog.json` 的專題系列與對應的
`themes/themes.json`、`themes/<T>/series-argument.json`，不執行任何寫入或模型呼叫。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from backend.api.config import DATA_BASE_PATH
from backend.pipeline.chapter_subunit_publish import preview_root

router = APIRouter(prefix="/public/topics", tags=["public-topics"])

_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_UNIT_ID_RE = re.compile(r"^U\d{1,4}$")

#: 按教授實際講授領域做輕量分組，不套系統神學教科書目錄。
TOPIC_GROUPS: tuple[dict[str, str], ...] = (
    {
        "id": "kingdom-salvation",
        "label": "神國、救恩與聖靈",
        "description": "圍繞神的國、永生、揀選預定、聖靈充滿等核心聖經主題的系統講論。",
    },
    {
        "id": "hermeneutics",
        "label": "認識聖經與解經方法",
        "description": "聖經權威、歸納法解經原則、比喻讀法與釋經實例。",
    },
    {
        "id": "apologetics",
        "label": "信仰的客觀證據與護教",
        "description": "從科學、預言、福音書歷史可信性與耶穌復活檢驗基督信仰根基。",
    },
)

#: 已發布專題系列的穩定 URL slug 與所屬領域。
TOPICAL_SERIES_SPECS: tuple[dict[str, Any], ...] = (
    {
        "slug": "kingdom-and-eternal-life",
        "series_id": "專題講論：神的國與永生",
        "title": "神的國與永生",
        "group_id": "kingdom-salvation",
        "featured": True,
    },
    {
        "slug": "election-and-empty-tomb",
        "series_id": "Ruxin 專題（2013春）：揀選預定與空墳墓",
        "title": "揀選預定與空墳墓",
        "group_id": "kingdom-salvation",
        "featured": False,
    },
    {
        "slug": "filled-with-the-spirit",
        "series_id": "專題講論：聖靈充滿",
        "title": "聖靈充滿",
        "group_id": "kingdom-salvation",
        "featured": False,
    },
    {
        "slug": "bible-and-hermeneutics-1",
        "series_id": "聖經與解經（一）：聖經權威與解經原則",
        "title": "聖經權威與解經原則（聖經與解經一）",
        "group_id": "hermeneutics",
        "featured": False,
    },
    {
        "slug": "bible-and-hermeneutics-2",
        "series_id": "聖經與解經（二）：解經要訣與釋經實例",
        "title": "解經要訣與釋經實例（聖經與解經二）",
        "group_id": "hermeneutics",
        "featured": False,
    },
    {
        "slug": "bible-and-hermeneutics-3",
        "series_id": "聖經與解經（三）：解經要義（英漢）",
        "title": "解經要義・英漢（聖經與解經三）",
        "group_id": "hermeneutics",
        "featured": False,
    },
    {
        "slug": "parables",
        "series_id": "專題講論：比喻",
        "title": "耶穌的比喻",
        "group_id": "hermeneutics",
        "featured": False,
    },
    {
        "slug": "resurrection-of-jesus",
        "series_id": "專題講論：耶穌的復活",
        "title": "耶穌的復活",
        "group_id": "apologetics",
        "featured": False,
    },
    {
        "slug": "science-prophecy-evidence",
        "series_id": "Ruxin 專題（2006）：科學、預言與信仰客觀證據",
        "title": "科學、預言與信仰客觀證據",
        "group_id": "apologetics",
        "featured": False,
    },
    {
        "slug": "christology-apologetics",
        "series_id": "Ruxin 專題（2013秋）：基督論護教與解經應用",
        "title": "基督論護教與解經應用",
        "group_id": "apologetics",
        "featured": False,
    },
)

_SPEC_BY_SLUG = {spec["slug"]: spec for spec in TOPICAL_SERIES_SPECS}
_GROUP_BY_ID = {group["id"]: group for group in TOPIC_GROUPS}

_QUESTION_SOURCE_LABELS = {
    "unit_question": "教授原問",
    "his_words": "教授原話",
    "editorial": "編輯歸納",
}

_EDGE_ATTRIBUTION_LABELS = {
    "explicit": "教授明言連結",
    "editorial": "編輯歸納",
}


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def published_catalog(data_root: Path) -> dict[str, Any]:
    return _read_json(preview_root(data_root) / "published" / "catalog.json")


def _unit_sort_key(unit_id: str) -> tuple[int, str]:
    match = re.match(r"^U(\d+)$", unit_id)
    return (int(match.group(1)), unit_id) if match else (999999, unit_id)


def _theme_sort_key(theme_id: str) -> tuple[int, str]:
    match = re.match(r"^T(\d+)$", theme_id)
    return (int(match.group(1)), theme_id) if match else (999999, theme_id)


def _resolve_jump(
    at_refs: list[str] | None,
    sentences: dict[str, dict[str, Any]],
    published_units: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """從句子級錨點（如 `U24#97`）解析出對應單元的精準錄音秒數與原話引句。"""
    if not at_refs:
        return None
    for ref in at_refs:
        sent = sentences.get(ref)
        if not isinstance(sent, dict):
            continue
        unit_id = str(sent.get("unit") or "").strip()
        if not unit_id or unit_id not in published_units:
            continue
        source_id = str(sent.get("source_id") or "").strip()
        start_ms = sent.get("start_ms")
        at_seconds = round(float(start_ms) / 1000.0, 2) if isinstance(start_ms, (int, float)) else None
        return {
            "ref": ref,
            "unit_id": unit_id,
            "recording": source_id or None,
            "at": at_seconds,
            "quote": str(sent.get("text") or "").strip(),
        }
    return None


def _build_theme_view(
    theme_meta: dict[str, Any],
    series_arg: dict[str, Any],
    published_units: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    theme_id = str(theme_meta.get("id") or "")
    q_meta = theme_meta.get("question") or {}
    q_arg = series_arg.get("question") or {}
    sentences = series_arg.get("sentences") or {}
    series_claims = series_arg.get("series_claims") or {}
    unit_claims = series_arg.get("unit_claims") or {}
    edges = series_arg.get("edges") or []

    q_source = str(q_meta.get("source") or "editorial")
    q_at = q_meta.get("at") or q_arg.get("at") or []

    # 依目標系列節點彙整各單元的支撐論點（edge: unit_claim -> A*/R*）
    supports_by_target: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        from_id = str(edge.get("from_id") or "")
        to_id = str(edge.get("to_id") or "")
        if "/" not in from_id or to_id not in series_claims:
            continue
        unit_id = from_id.split("/", 1)[0]
        if unit_id not in published_units:
            continue
        uc = unit_claims.get(from_id) or {}
        u_pub = published_units[unit_id]
        edge_at = edge.get("at") or uc.get("at") or []
        attr = str(edge.get("attribution") or "editorial")
        supports_by_target.setdefault(to_id, []).append(
            {
                "claim_id": from_id,
                "unit_id": unit_id,
                "unit_title": str(u_pub.get("title") or unit_id),
                "passage": str(u_pub.get("passage") or ""),
                "statement": str(uc.get("statement") or ""),
                "relation": str(edge.get("relation") or "supports"),
                "reason": str(edge.get("reason") or ""),
                "attribution": attr,
                "attribution_label": _EDGE_ATTRIBUTION_LABELS.get(attr, "編輯歸納"),
                "jump": _resolve_jump(edge_at, sentences, published_units),
            }
        )

    answers: list[dict[str, Any]] = []
    refutations: list[dict[str, Any]] = []
    for claim_id, claim in series_claims.items():
        if not isinstance(claim, dict):
            continue
        kind = str(claim.get("kind") or "")
        item = {
            "id": claim_id,
            "kind": kind,
            "statement": str(claim.get("statement") or ""),
            "existing_claim": str(claim.get("existing_claim") or ""),
            "jump": _resolve_jump(claim.get("at"), sentences, published_units),
            "supports": supports_by_target.get(claim_id, []),
        }
        if kind == "answer":
            answers.append(item)
        elif kind == "refutation":
            refutations.append(item)

    # 整理成員單元（去重並保留在系列中的角色摘要）
    seen_units: set[str] = set()
    member_units: list[dict[str, Any]] = []
    for member in theme_meta.get("members") or []:
        uid = str(member.get("unit") or "").strip()
        if not uid or uid in seen_units or uid not in published_units:
            continue
        seen_units.add(uid)
        u_pub = published_units[uid]
        member_units.append(
            {
                "unit_id": uid,
                "title": str(u_pub.get("title") or uid),
                "passage": str(u_pub.get("passage") or ""),
                "part": str(member.get("part") or ""),
                "verdict": str(member.get("verdict") or ""),
                "jump": _resolve_jump(member.get("at"), sentences, published_units),
            }
        )
    member_units.sort(key=lambda row: _unit_sort_key(row["unit_id"]))

    return {
        "id": theme_id,
        "question": {
            "statement": str(q_meta.get("statement") or q_arg.get("statement") or ""),
            "source": q_source,
            "source_label": _QUESTION_SOURCE_LABELS.get(q_source, "編輯歸納"),
            "ref": str(q_meta.get("ref") or ""),
            "jump": _resolve_jump(q_at, sentences, published_units),
        },
        "answers": answers,
        "refutations": refutations,
        "member_units": member_units,
    }


def build_topics_index(data_root: Path) -> dict[str, Any]:
    """組裝所有已發布專題系列的清單與自然分組。"""
    cat = published_catalog(data_root)
    series_root = data_root / "unit_argument_series"

    topics: list[dict[str, Any]] = []
    for spec in TOPICAL_SERIES_SPECS:
        sid = spec["series_id"]
        pub_units = cat.get(sid)
        if not isinstance(pub_units, dict) or not pub_units:
            continue
        th_data = _read_json(series_root / sid / "themes" / "themes.json")
        raw_themes = th_data.get("themes") or []
        sample_questions = [
            str((t.get("question") or {}).get("statement") or "").strip()
            for t in raw_themes[:3]
            if str((t.get("question") or {}).get("statement") or "").strip()
        ]
        group = _GROUP_BY_ID[spec["group_id"]]
        topics.append(
            {
                "slug": spec["slug"],
                "series_id": sid,
                "title": spec["title"],
                "group_id": group["id"],
                "group_label": group["label"],
                "featured": bool(spec.get("featured")),
                "unit_count": len(pub_units),
                "theme_count": len(raw_themes),
                "sample_questions": sample_questions,
            }
        )

    groups_out = [
        {
            **group,
            "topics": [t for t in topics if t["group_id"] == group["id"]],
        }
        for group in TOPIC_GROUPS
        if any(t["group_id"] == group["id"] for t in topics)
    ]
    return {"groups": groups_out, "topics": topics}


def build_topic_detail(data_root: Path, slug: str) -> dict[str, Any]:
    """組裝單一專題系列的三級漸進披露資料。"""
    spec = _SPEC_BY_SLUG.get(slug)
    if not spec:
        raise HTTPException(status_code=404, detail="找不到這個專題。")

    sid = spec["series_id"]
    cat = published_catalog(data_root)
    pub_units = cat.get(sid)
    if not isinstance(pub_units, dict) or not pub_units:
        raise HTTPException(status_code=404, detail="這個專題尚未發布。")

    themes_dir = data_root / "unit_argument_series" / sid / "themes"
    th_data = _read_json(themes_dir / "themes.json")
    raw_themes = sorted(
        th_data.get("themes") or [],
        key=lambda t: _theme_sort_key(str(t.get("id") or "")),
    )

    themes_out: list[dict[str, Any]] = []
    unit_to_themes: dict[str, list[str]] = {}
    for t_meta in raw_themes:
        tid = str(t_meta.get("id") or "")
        if not tid:
            continue
        sa = _read_json(themes_dir / tid / "series-argument.json")
        if not sa:
            continue
        view = _build_theme_view(t_meta, sa, pub_units)
        themes_out.append(view)
        for m in view["member_units"]:
            unit_to_themes.setdefault(m["unit_id"], []).append(tid)

    ordered_unit_ids = sorted(pub_units.keys(), key=_unit_sort_key)
    units_out: list[dict[str, Any]] = []
    units_without_theme: list[dict[str, Any]] = []
    for uid in ordered_unit_ids:
        entry = pub_units[uid]
        tids = unit_to_themes.get(uid, [])
        row = {
            "unit_id": uid,
            "title": str(entry.get("title") or uid),
            "passage": str(entry.get("passage") or ""),
            "source": str(entry.get("source") or ""),
            "version": str(entry.get("version") or ""),
            "theme_ids": tids,
        }
        units_out.append(row)
        if not tids:
            units_without_theme.append(row)

    group = _GROUP_BY_ID[spec["group_id"]]
    return {
        "slug": spec["slug"],
        "series_id": sid,
        "title": spec["title"],
        "group_id": group["id"],
        "group_label": group["label"],
        "unit_count": len(units_out),
        "theme_count": len(themes_out),
        "themes": themes_out,
        "units_without_theme": units_without_theme,
        "units": units_out,
    }


def load_topic_unit_playback(data_root: Path, slug: str, unit_id: str) -> dict[str, Any]:
    """讀取單一專題單元已發布的同步 PPT 播放包（ListeningIndex）。"""
    spec = _SPEC_BY_SLUG.get(slug)
    if not spec or not _UNIT_ID_RE.fullmatch(unit_id):
        raise HTTPException(status_code=404, detail="找不到這個專題單元。")

    sid = spec["series_id"]
    cat = published_catalog(data_root)
    entry = (cat.get(sid) or {}).get(unit_id)
    if not isinstance(entry, dict):
        raise HTTPException(status_code=404, detail="這個單元尚未發布。")

    version = str(entry.get("version") or "")
    if not _SHA256_RE.fullmatch(version):
        raise HTTPException(status_code=404, detail="播放版本無效。")

    snap_path = preview_root(data_root) / "published" / f"{version}.json"
    if not snap_path.is_file():
        raise HTTPException(status_code=404, detail="找不到已發布的播放快照。")

    payload = json.loads(snap_path.read_text(encoding="utf-8"))
    playback = payload.get("playback")
    if not isinstance(playback, dict):
        raise HTTPException(status_code=404, detail="播放快照格式不完整。")

    return {
        "slug": spec["slug"],
        "series_title": spec["title"],
        "unit_id": unit_id,
        "title": str(entry.get("title") or unit_id),
        "passage": str(entry.get("passage") or ""),
        "source": str(entry.get("source") or ""),
        "version": version,
        "index": playback,
    }


@router.get("")
def list_topics() -> dict[str, Any]:
    return build_topics_index(Path(DATA_BASE_PATH))


@router.get("/{slug}")
def get_topic(slug: str) -> dict[str, Any]:
    return build_topic_detail(Path(DATA_BASE_PATH), slug)


@router.get("/{slug}/units/{unit_id}/playback")
def get_topic_unit_playback(slug: str, unit_id: str) -> dict[str, Any]:
    return load_topic_unit_playback(Path(DATA_BASE_PATH), slug, unit_id)
