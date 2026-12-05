"""Reorganize coarse sermon_series.json entries into logical book/retreat series with top-level groups (#981).

Design invariants:
  - Preserves all 9 already-completed Matthew series (id, metadata, and exact lecture order) untouched.
  - Adds top-level ``group`` (book or major topical category) and optional ``independent_lectures`` flag.
  - Splits coarse multi-year book series (Ruxin John, Ruxin Romans, Dallas Romans, 1-2 Corinthians,
    1 Timothy, Bible & Hermeneutics, Ruxin Standalone Topics) into logical 2-9 lecture series while
    fixing chronological interleaving bugs.
  - Enforces strict 1-to-1 sermon set preservation (zero lost sermons, zero duplicates).
"""
from __future__ import annotations

import argparse
import json
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

DEFAULT_DATA_BASE_DIR = Path("/opt/homebrew/var/www/church/web/data")

# Canonical top-level group display order (Scripture books first, then topical groups).
GROUP_ORDER: list[str] = [
    "馬太福音",
    "約翰福音",
    "羅馬書",
    "哥林多前書",
    "哥林多後書",
    "教牧書信",
    "聖經與解經",
    "專題講論",
    "洗禮與見證",
    "問答與雜題",
]

# Completed Matthew series whose IDs & lecture lists must remain untouched to preserve DB/pipeline bindings.
PRESERVED_MATTHEW_IDS: set[str] = {
    "2011 NYSC 專題：馬太福音釋經（二）",
    "2012 NYSC 專題：馬太福音釋經（三）",
    "2016 NYSC 專題：馬太福音釋經（四）",
    "2016 NYSC 專題：馬太福音釋經（五）",
    "2017 NYSC 專題：馬太福音釋經（六）",
    "2018 NYSC 專題：馬太福音釋經（七）",
    "2021 NYSC 專題：馬太福音釋經（八)",
    "2022年 NYSC 專題：馬太福音釋經（九）",
    "马太福音 24-28 释经",
}

EXCLUDED_DUPLICATE_MATTHEW_IDS: set[str] = {
    "2023年 NYSC 專題：馬太福音書釋經",
    "馬太福音24 章 釋經",
    "Ruxin 馬太福音釋經",
}

SIMPLE_GROUP_MAP: dict[str, tuple[str, bool]] = {
    "2011 NYSC 專題：馬太福音釋經（二）": ("馬太福音", False),
    "2012 NYSC 專題：馬太福音釋經（三）": ("馬太福音", False),
    "2016 NYSC 專題：馬太福音釋經（四）": ("馬太福音", False),
    "2016 NYSC 專題：馬太福音釋經（五）": ("馬太福音", False),
    "2017 NYSC 專題：馬太福音釋經（六）": ("馬太福音", False),
    "2018 NYSC 專題：馬太福音釋經（七）": ("馬太福音", False),
    "2021 NYSC 專題：馬太福音釋經（八)": ("馬太福音", False),
    "2022年 NYSC 專題：馬太福音釋經（九）": ("馬太福音", False),
    "2023年 NYSC 專題：馬太福音書釋經": ("馬太福音", False),
    "马太福音 24-28 释经": ("馬太福音", False),
    "馬太福音24 章 釋經": ("馬太福音", False),
    "Ruxin 馬太福音釋經": ("馬太福音", False),
    "達拉斯聖道教會：提多書釋經": ("教牧書信", False),
    "得救與重生": ("專題講論", False),
    "專題講論：聖靈充滿": ("專題講論", False),
    "專題講論：神的國與永生": ("專題講論", False),
    "專題講論：耶穌的復活": ("專題講論", False),
    "專題講論：比喻": ("專題講論", False),
    "專題講論：雜題": ("問答與雜題", True),
    "Ruxin 問答": ("問答與雜題", True),
}


def _norm_id(raw: str) -> str:
    return raw.strip("\u200b ")


def _parse_iso_date(raw: str) -> date | None:
    s = (raw or "").strip()[:10]
    if len(s) == 10:
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None
    return None


def _date_prefix(meta: dict[str, Any]) -> str:
    return str(meta.get("deliver_date") or "").strip()


def _make_entry(
    series_id: str,
    group: str,
    sermons: list[str],
    *,
    title: str = "",
    summary: str = "",
    topics: str = "",
    keypoints: str = "",
    independent_lectures: bool = False,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": series_id,
        "group": group,
        "title": title or series_id,
        "summary": summary,
        "topics": topics,
        "keypoints": keypoints,
        "sermons": sermons,
    }
    if independent_lectures:
        entry["independent_lectures"] = True
    return entry


def _split_ruxin_john(sermons: list[str], meta_by_item: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort chronologically and split Ruxin John (62 lectures) into its 14 retreat sessions."""
    # Sort by deliver_date then original index (fixes cross-retreat interleaving).
    indexed = [
        (_parse_iso_date(_date_prefix(meta_by_item.get(item, {}))) or date.max, idx, item)
        for idx, item in enumerate(sermons)
    ]
    indexed.sort(key=lambda r: (r[0], r[1]))

    # Cluster into retreats: gap > 10 days starts a new retreat session.
    clusters: list[list[tuple[date, str]]] = []
    for dt, _idx, item in indexed:
        if not clusters or (dt - clusters[-1][-1][0]).days > 10:
            clusters.append([(dt, item)])
        else:
            clusters[-1].append((dt, item))

    # 2013-03-29..04-07 (8 lectures, 10.5h) has an unfinished sanctification argument across
    # #4 (2013-03-31) -> #5 (2013-04-05), so split cleanly at #3/#4 into 4.6h (3 lec) + 5.9h (5 lec).
    refined_clusters: list[tuple[str, str, list[str]]] = []
    labels_by_ym = {
        "2007-10": "引言、道成肉身與永生",
        "2008-03": "道成肉身、恩典與真理",
        "2008-11": "帳幕、施洗約翰與新約記號",
        "2009-03": "約三至六章：重生、真敬拜與子的權柄",
        "2009-11": "在靈與真理中敬拜與神的吸引",
        "2010-04": "救恩的條件性、活水江河與世界的光",
        "2010-11": "吃肉喝血、持續相信與「我是」的神性",
        "2011-04": "約八至十四章：真理自由、好牧人與新命令",
        "2011-11": "約十四至十五章：真葡萄樹與神的榮耀",
        "2012-04": "聖靈保惠師的工作與理性根基",
        "2012-11": "奉主名祈求與分離禱告",
        "2013-11": "受審、受難、復活與真愛",
    }
    for cluster in clusters:
        ym = cluster[0][0].strftime("%Y-%m")
        items = [item for _, item in cluster]
        if ym == "2013-03" and len(items) == 8:
            refined_clusters.append(("2013-03", "約十七章大祭司禱告：榮耀、保守與喜樂", items[:3]))
            refined_clusters.append(("2013-03..04", "約十七至十八章：成聖、合一與受難被捕", items[3:]))
        else:
            refined_clusters.append((ym, labels_by_ym.get(ym, f"{ym} 營會"), items))

    cn_nums = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二", "十三", "十四"]
    out: list[dict[str, Any]] = []
    for i, (ym, subtitle, items) in enumerate(refined_clusters):
        num = cn_nums[i] if i < len(cn_nums) else str(i + 1)
        sid = f"Ruxin 約翰福音釋經（{num}）：{ym} {subtitle}"
        out.append(_make_entry(sid, "約翰福音", items, title=subtitle))
    return out


def _split_ruxin_romans(sermons: list[str], meta_by_item: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Split Ruxin Romans (42 lectures) into 11 chronological retreat sessions."""
    # Group by YYYY-MM prefix (2018-04, 2019-04 have YYYY-MM; last 2 Romans 9 lectures have no date -> join 2020-11).
    buckets: dict[str, list[tuple[str, int, str]]] = {}
    for idx, item in enumerate(sermons):
        dt = _date_prefix(meta_by_item.get(item, {}))
        ym = dt[:7] if len(dt) >= 7 else "2020-11"
        buckets.setdefault(ym, []).append((dt or "9999-99-99", idx, item))

    subtitle_map = {
        "2014-04": "引論與「義」的觀念",
        "2014-11": "羅 1 神的義、信心與忿怒",
        "2015-04": "羅 2–3 審判、良心與割禮",
        "2015-11": "羅 3 救恩、挽回祭與聖約",
        "2016-03": "羅 4–5 因信稱義與亞當基督對比",
        "2016-11": "羅 5–6 罪的本質、稱義與救贖範圍",
        "2017-04": "羅 6 與基督同死同復活",
        "2017-11": "羅 6 成聖與永生",
        "2018-04": "羅 7 脫離摩西律法與基督的律法",
        "2019-04": "羅 8 脫離定罪與聖靈內住",
        "2020-11": "羅 8–9 完備救恩、預定與揀選",
    }
    cn_nums = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一"]
    out: list[dict[str, Any]] = []
    for i, ym in enumerate(sorted(buckets.keys())):
        rows = sorted(buckets[ym], key=lambda r: (r[0], r[1]))
        num = cn_nums[i] if i < len(cn_nums) else str(i + 1)
        sub = subtitle_map.get(ym, f"{ym} 營會")
        sid = f"Ruxin 羅馬書釋經（{num}）：{ym} {sub}"
        out.append(_make_entry(sid, "羅馬書", [r[2] for r in rows], title=sub))
    return out


def _split_dallas_romans(
    rom1: list[str], rom2: list[str], meta_by_item: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Fix date ordering and split Dallas Romans (19 + 12 = 31 lectures) into 6 logical series."""
    # Sort rom1 chronologically so 2019-03-31 joins 2019-03..04 (Romans 3-4) instead of sitting at #19.
    r1_sorted = sorted(
        rom1,
        key=lambda item: (_date_prefix(meta_by_item.get(item, {})) or "9999", rom1.index(item)),
    )
    # r1_sorted now has 19 items:
    #   0..4: 2019-03-17 .. 2019-04-14 (5 lec, Rom 3-4)
    #   5..9: 2019-05-26 .. 2019-08-25 (5 lec, Rom 5-6)
    #   10..14: 2019-09-22 .. 2019-12-01 (5 lec, Rom 7-8)
    #   15..18: 2019-12-08 .. 2019-12-29 (4 lec, Rom 11)
    # rom2 has 12 items:
    #   0..5: Rom 10 + 2020-03-29..2020-06-14 (6 lec, Rom 10-11)
    #   6..11: 2020-06-21..2020-07-26 (6 lec, Rom 12-14)
    specs = [
        ("達拉斯聖道教會：羅馬書釋經（一）羅 3–4", "挽回祭、聖約與因信稱義", r1_sorted[0:5]),
        ("達拉斯聖道教會：羅馬書釋經（二）羅 5–6", "稱義、恩典與基督聯合", r1_sorted[5:10]),
        ("達拉斯聖道教會：羅馬書釋經（三）羅 7–8", "向律法死與生命的靈", r1_sorted[10:15]),
        ("達拉斯聖道教會：羅馬書釋經（四）羅 11（2019）", "揀選得救恩（2019）", r1_sorted[15:19]),
        ("達拉斯聖道教會：羅馬書釋經（五）羅 10–11（2020）", "揀選的真義與持守信心（2020）", rom2[0:6]),
        ("達拉斯聖道教會：羅馬書釋經（六）羅 12–14", "全人活祭與基督徒實踐", rom2[6:12]),
    ]
    return [_make_entry(sid, "羅馬書", items, title=sub) for sid, sub, items in specs]


def _split_1cor(sermons: list[str]) -> list[dict[str, Any]]:
    """Split 1 Corinthians (32 lectures) into 7 non-overlapping 2.4-6.5h passage blocks."""
    specs = [
        ("哥林多前書釋經（一）：林前 1–2", "教會合一與神的智慧", sermons[0:5]),
        ("哥林多前書釋經（二）：林前 3–4", "神的僕人與忠心管家", sermons[5:7]),
        ("哥林多前書釋經（三）：林前 5–7", "教會紀律與婚姻真理", sermons[7:12]),
        ("哥林多前書釋經（四）：林前 8–10", "祭偶像之物、自由與鑒戒", sermons[12:18]),
        ("哥林多前書釋經（五）：林前 11–12", "蒙頭、聖餐與屬靈恩賜", sermons[18:23]),
        ("哥林多前書釋經（六）：林前 13–14", "真愛、方言與聚會秩序", sermons[23:29]),
        ("哥林多前書釋經（七）：林前 15", "基督復活與榮耀身體", sermons[29:32]),
    ]
    return [_make_entry(sid, "哥林多前書", items, title=sub) for sid, sub, items in specs]


def _split_2cor(sermons: list[str]) -> list[dict[str, Any]]:
    """Split 2 Corinthians (24 lectures) into 6 non-overlapping 2.4-7.0h passage blocks.

    Keeps S 230326 -> S 230402 (Phil 2:6-11 morphē) together inside 林後 8, and splits
    at the 3-week break before S 230424 (林後 9).
    """
    specs = [
        ("達拉斯聖道教會：哥林多後書釋經（一）林後 1 上", "苦難安慰、良心與信實之神", sermons[0:4]),
        ("達拉斯聖道教會：哥林多後書釋經（二）林後 1 下–2", "聖靈憑據、信心根基與教會管教", sermons[4:8]),
        ("達拉斯聖道教會：哥林多後書釋經（三）林後 6–7", "見提多與屬神的憂愁", sermons[8:13]),
        ("達拉斯聖道教會：哥林多後書釋經（四）林後 8", "受苦奉獻、理性察驗與基督的謙卑", sermons[13:19]),
        ("達拉斯聖道教會：哥林多後書釋經（五）林後 9", "甘心樂捐與行善不誇耀", sermons[19:22]),
        ("達拉斯聖道教會：哥林多後書釋經（六）林後 10–12", "使徒權柄與攻破營壘", sermons[22:24]),
    ]
    return [_make_entry(sid, "哥林多後書", items, title=sub) for sid, sub, items in specs]


def _split_1tim(sermons: list[str]) -> list[dict[str, Any]]:
    """Split 1 Timothy (14 lectures, 17.9h) into 4 non-overlapping 3.6-5.7h chapter blocks."""
    specs = [
        ("達拉斯聖道教會：提摩太前書釋經（一）提前 1", "持守真道、罪魁蒙恩與傳道人生命", sermons[0:4]),
        ("達拉斯聖道教會：提摩太前書釋經（二）提前 2", "中保、教會生活與女性教導權柄", sermons[4:7]),
        ("達拉斯聖道教會：提摩太前書釋經（三）提前 3–4", "長老職分、真理應用與抵擋異端", sermons[7:11]),
        ("達拉斯聖道教會：提摩太前書釋經（四）提前 5–6", "尊榮長老與為真道打美好的仗", sermons[11:14]),
    ]
    return [_make_entry(sid, "教牧書信", items, title=sub) for sid, sub, items in specs]


def _split_2tim(sermons: list[str]) -> list[dict[str, Any]]:
    """Split 2 Timothy (9 lectures, 10.7h) at the clean ch. 2 / ch. 3 boundary (7.1h + 3.6h)."""
    specs = [
        ("達拉斯聖道教會：提摩太後書釋經（上）提後 1–2", "勸勉提摩太、與主聯合與清心追求", sermons[0:6]),
        ("達拉斯聖道教會：提摩太後書釋經（下）提後 3–4", "抵擋背道、聖經來源與務要傳道", sermons[6:9]),
    ]
    return [_make_entry(sid, "教牧書信", items, title=sub) for sid, sub, items in specs]


def _split_bible_hermeneutics(sermons: list[str]) -> list[dict[str, Any]]:
    """Split Bible & Hermeneutics (13 lectures) into 3 clean 3.0-6.7h blocks."""
    specs = [
        ("聖經與解經（一）：聖經權威與解經原則", "正典權威、解經謬誤與應用原則", sermons[0:5]),
        ("聖經與解經（二）：解經要訣與釋經實例", "新約可靠性、神的義與真敬拜實例", sermons[5:10]),
        ("聖經與解經（三）：解經要義（英漢）", "雙語解經專題（3 講）", sermons[10:13]),
    ]
    return [_make_entry(sid, "聖經與解經", items, title=sub) for sid, sub, items in specs]


def _split_ruxin_standalone(sermons: list[str], meta_by_item: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Separate multi-lecture topical retreats, baptism talks, and standalone sermons in Ruxin 獨立主題 (46)."""
    retreat_2006: list[str] = []
    retreat_2013_spring: list[str] = []
    retreat_2013_fall: list[str] = []
    baptism: list[str] = []
    standalone: list[str] = []

    for item in sermons:
        meta = meta_by_item.get(item, {})
        dt = _date_prefix(meta)
        title = str(meta.get("title") or item)
        if dt.startswith("2006-08-"):
            retreat_2006.append(item)
        elif dt in {"2013-03-30", "2013-03-31"}:
            retreat_2013_spring.append(item)
        elif dt.startswith("2013-09-"):
            retreat_2013_fall.append(item)
        elif "洗禮" in title or "受洗" in title:
            baptism.append(item)
        else:
            standalone.append(item)

    return [
        _make_entry(
            "Ruxin 專題（2006）：科學、預言與信仰客觀證據",
            "專題講論",
            retreat_2006,
            title="科學、預言與信仰客觀證據",
        ),
        _make_entry(
            "Ruxin 專題（2013春）：揀選預定與空墳墓",
            "專題講論",
            retreat_2013_spring,
            title="揀選預定與基督空墳墓",
        ),
        _make_entry(
            "Ruxin 專題（2013秋）：基督論護教與解經應用",
            "專題講論",
            retreat_2013_fall,
            title="基督論護教、重生與解經應用",
        ),
        _make_entry(
            "Ruxin 洗禮的意義與受洗見證",
            "洗禮與見證",
            baptism,
            title="歷屆營會洗禮講道與見證（各講獨立）",
            independent_lectures=True,
        ),
        _make_entry(
            "Ruxin 單篇專題",
            "問答與雜題",
            standalone,
            title="歷屆單篇主題講道（各講獨立）",
            independent_lectures=True,
        ),
    ]


def reorganize_series(
    current_series: list[dict[str, Any]],
    sermons_meta: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Produce the reorganized logical series list and verify 100% 1-to-1 sermon coverage."""
    meta_by_item = {s["item"]: s for s in sermons_meta if isinstance(s, dict) and s.get("item")}
    by_norm: dict[str, dict[str, Any]] = {_norm_id(e["id"]): e for e in current_series}

    out: list[dict[str, Any]] = []

    # 1. Preserve simple / completed series (adding `group` and optional `independent_lectures`).
    for entry in current_series:
        nid = _norm_id(entry["id"])
        if nid in SIMPLE_GROUP_MAP:
            group, indep = SIMPLE_GROUP_MAP[nid]
            cloned = dict(entry)
            cloned["group"] = group
            if indep:
                cloned["independent_lectures"] = True
            if nid in EXCLUDED_DUPLICATE_MATTHEW_IDS:
                cloned["argument_excluded"] = True
                cloned["argument_excluded_reason"] = "與已入庫馬太福音系列內容重複"
            out.append(cloned)

    # 2. Split coarse series.
    if "Ruxin 約翰福音釋經" in by_norm:
        out.extend(_split_ruxin_john(by_norm["Ruxin 約翰福音釋經"]["sermons"], meta_by_item))
    if "羅馬書釋經" in by_norm and "達拉斯聖道教會：羅馬書釋經（二）" in by_norm:
        out.extend(
            _split_dallas_romans(
                by_norm["羅馬書釋經"]["sermons"],
                by_norm["達拉斯聖道教會：羅馬書釋經（二）"]["sermons"],
                meta_by_item,
            )
        )
    if "Ruxin 羅馬書釋經" in by_norm:
        out.extend(_split_ruxin_romans(by_norm["Ruxin 羅馬書釋經"]["sermons"], meta_by_item))
    if "哥林多前書 釋經" in by_norm:
        out.extend(_split_1cor(by_norm["哥林多前書 釋經"]["sermons"]))
    if "達拉斯聖道教會：哥林多後書釋經" in by_norm:
        out.extend(_split_2cor(by_norm["達拉斯聖道教會：哥林多後書釋經"]["sermons"]))
    if "達拉斯聖道教會：提摩太前書釋經" in by_norm:
        out.extend(_split_1tim(by_norm["達拉斯聖道教會：提摩太前書釋經"]["sermons"]))
    if "達拉斯聖道教會：提摩太後書釋經" in by_norm:
        out.extend(_split_2tim(by_norm["達拉斯聖道教會：提摩太後書釋經"]["sermons"]))
    if "聖經與解經" in by_norm:
        out.extend(_split_bible_hermeneutics(by_norm["聖經與解經"]["sermons"]))
    if "Ruxin 獨立主題" in by_norm:
        out.extend(_split_ruxin_standalone(by_norm["Ruxin 獨立主題"]["sermons"], meta_by_item))

    # 3. Order by canonical GROUP_ORDER, and keep pastoral epistles in biblical order (1 Tim -> 2 Tim -> Titus).
    group_rank = {g: i for i, g in enumerate(GROUP_ORDER)}

    def _intra_rank(e: dict[str, Any]) -> int:
        if e.get("group") == "教牧書信":
            sid = e["id"]
            if "提摩太前書" in sid:
                return 0
            if "提摩太後書" in sid:
                return 1
            if "提多書" in sid:
                return 2
        return 100

    out.sort(key=lambda e: (group_rank.get(e.get("group", ""), 999), _intra_rank(e)))

    # 4. Verify strict invariants.
    orig_sermons = [s for e in current_series for s in e.get("sermons", [])]
    new_sermons = [s for e in out for s in e.get("sermons", [])]
    if len(new_sermons) != len(set(new_sermons)):
        dups = [s for s in set(new_sermons) if new_sermons.count(s) > 1]
        raise ValueError(f"Duplicate sermons after reorganization: {dups[:5]}")
    if set(orig_sermons) != set(new_sermons):
        missing = sorted(set(orig_sermons) - set(new_sermons))
        extra = sorted(set(new_sermons) - set(orig_sermons))
        raise ValueError(f"Sermon set mismatch: missing={missing[:5]}, extra={extra[:5]}")
    ids = [_norm_id(e["id"]) for e in out]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate series IDs after reorganization")
    for pid in PRESERVED_MATTHEW_IDS:
        if pid in by_norm:
            matched = [e for e in out if _norm_id(e["id"]) == pid]
            if len(matched) != 1 or matched[0]["sermons"] != by_norm[pid]["sermons"]:
                raise ValueError(f"Preserved Matthew series changed: {pid}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reorganize sermon_series.json into logical series with groups")
    parser.add_argument("--data-base-dir", type=Path, default=DEFAULT_DATA_BASE_DIR)
    parser.add_argument("--apply", action="store_true", help="Write backup + updated sermon_series.json")
    args = parser.parse_args(argv)

    cfg = args.data_base_dir / "config"
    series_path = cfg / "sermon_series.json"
    sermon_path = cfg / "sermon.json"

    current = json.loads(series_path.read_text(encoding="utf-8"))
    sermons_meta = json.loads(sermon_path.read_text(encoding="utf-8"))
    reorg = reorganize_series(current, sermons_meta)

    by_group: dict[str, list[dict[str, Any]]] = {}
    for e in reorg:
        by_group.setdefault(e["group"], []).append(e)

    total_sermons = sum(len(e["sermons"]) for e in reorg)
    print(f"Reorganized: {len(current)} -> {len(reorg)} series across {len(by_group)} groups ({total_sermons} sermons)")
    for g in GROUP_ORDER:
        entries = by_group.get(g, [])
        if not entries:
            continue
        g_sermons = sum(len(e["sermons"]) for e in entries)
        print(f"\n[{g}] ({len(entries)} series, {g_sermons} lectures)")
        for e in entries:
            flag = " [independent]" if e.get("independent_lectures") else ""
            print(f"  - {e['id']} ({len(e['sermons'])}){flag}")

    if args.apply:
        ts = datetime.now().strftime("%Y%m%d%H%M%S")
        backup = cfg / f"sermon_series.json.bak-{ts}"
        shutil.copy2(series_path, backup)
        tmp = cfg / f".sermon_series.json.tmp-{ts}"
        tmp.write_text(json.dumps(reorg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(series_path)
        print(f"\nBackup: {backup}")
        print(f"Updated: {series_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
