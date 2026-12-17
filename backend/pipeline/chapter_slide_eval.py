"""按章投影片的自評：逐句走一遍錄音，看他此刻講的和畫面此刻顯示的對不對得上。

負責人 2026-11-16 列的不可以：
1. 教授講要點 A，投影片亮著 B；
2. 教授論證 X，投影片顯示不相關的；
3. 教授在念某節經文，投影片根本沒顯示；
4. 教授講希臘文文法，投影片裡沒有。

1、2 由 `chapter_slide_claims.retime` 與 `argument_alignment` 處理（要點時間按論證步驟定，
畫面要有同一 Claim 的要點）。這裡逐句查 3 和 4，兩項都只看程序判得準的訊號：
- 3：一句逐字稿一半以上的相鄰兩字出現在某節和合本裡（與聆聽頁跟讀同一準則），
  而且這句與該節吻合度達 0.7，並有足夠的經文字詞覆蓋，才由程式判定正在念；畫面此刻要顯示該節。
- 4：一句裡有希臘文或希伯來文字母，或講到「原文、時態、現在式、將來式」等，
  畫面那一張要有原文註解或提到它的要點。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from tempfile import NamedTemporaryFile
from pathlib import Path
from typing import Any

from backend.pipeline import chapter_slide_arguments, chapter_slide_point_timing, chapter_slides

#: 他念經文的判斷：這句的相鄰兩字有這麼多比例出現在某一節。
READING_SHARE = 0.7
#: 已顯示的經文只要有一節與這句這麼相近，就算畫面上有他念的經文。
SHOWN_SHARE = 0.5
_ORIGINAL_SCRIPT = re.compile(r"[Ͱ-Ͽἀ-῿֐-׿]")
_GREEK_WORD = re.compile(r"[Ͱ-Ͽἀ-῿]{2,}")
_GREEK_TRANSLIT = {
    "α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "e",
    "θ": "th", "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x",
    "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "u",
    "φ": "ph", "χ": "ch", "ψ": "ps", "ω": "o",
}
_GRAMMAR_WORDS = re.compile(
    r"原文|希臘文|希伯來文|亞蘭文|文法|語法|時態|時式|現在式|將來式|未來式|過去式|不定過去"
    r"|複數|單數|後綴|字根|語態|動詞|名詞|形容詞|副詞|介詞|詞形|分詞|不定詞|命令式|主格|受格|屬格|與格"
)
_EDITORIAL_ORIGINAL_GLOSS = re.compile(r"[（(]\s*[Ͱ-Ͽἀ-῿֐-׿\s,.;:·]+\s*[）)]")
# A language name alone is background, not a note to show (owner 2026-12-01, U11: 「只懂希臘文的人
# 不會這樣講」 argues from the Aramaic setting). He is explaining the original only when the
# sentence also talks about a word, its meaning or its grammar, or names a tense.
_LANGUAGE = r"(?:原文|希臘文|希伯來文|亞蘭文)"
_ABOUT_WORDS = r"(?:字|詞|意思|意義|文法|語法|動詞|名詞|語態)"
_EXPLAINS_ORIGINAL = re.compile(
    rf"時態|現在式|將來式|未來式|過去式|不定過去|{_LANGUAGE}[^。？！]{{0,8}}{_ABOUT_WORDS}"
    rf"|{_ABOUT_WORDS}[^。？！]{{0,8}}{_LANGUAGE}")


_S2T = None


def _greek_transliterations(text: str) -> set[str]:
    """Return lowercase Latin transliterations for Greek words appearing in `text`."""
    out: set[str] = set()
    for word in _GREEK_WORD.findall(text):
        stripped = "".join(
            ch for ch in unicodedata.normalize("NFD", word.lower())
            if not unicodedata.combining(ch)
        )
        base = "".join(_GREEK_TRANSLIT.get(ch, "") for ch in stripped)
        if len(base) >= 3:
            out.add(base)
            if "u" in base:
                out.add(base.replace("u", "y"))
    return out


def _mentions_transliteration(text: str, translits: set[str]) -> bool:
    if not translits:
        return False
    words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", text)}
    return bool(words & translits)


def _to_traditional(text: str) -> str:
    global _S2T
    if _S2T is None:
        from opencc import OpenCC

        _S2T = OpenCC("s2t")
    return _S2T.convert(text)


_CUV_VARIANTS = str.maketrans({
    "祂": "他",
    "祢": "你",
    "做": "作",
    "裡": "裏",
    "着": "著",
    "才": "纔",
    "什": "甚",
})


def _bigrams(text: str) -> set[str]:
    han = "".join(re.findall(r"[㐀-鿿]", _to_traditional(text).translate(_CUV_VARIANTS)))
    return {han[i:i + 2] for i in range(len(han) - 1)}


def _share(pairs: set[str], verse: set[str]) -> float:
    return len(pairs & verse) / len(pairs) if len(pairs) >= 5 and verse else 0.0


def _is_reading(pairs: set[str], verse: set[str]) -> bool:
    # A short phrase in a story can resemble a verse without being a reading.
    # Require half of the verse or a longer match for the automatic decision.
    return _share(pairs, verse) >= READING_SHARE and (
        len(pairs & verse) >= 12 or _share(verse, pairs) >= 0.5)


def _reading_samples(text: str):
    # An explicit quotation can contain two disjoint verses in one sentence.
    # Keep the full sentence for paraphrase detection and split only quoted omissions.
    yield _bigrams(text)
    for quote in re.findall(r"[「『“]([^」』”]+)[」』”]", text):
        if re.search(r"…+|\.{3,}", quote):
            yield from (_bigrams(part) for part in re.split(r"…+|\.{3,}", quote))


class Bible:
    """和合本，按書和章讀進來一次。"""

    def __init__(self, root: Path | None = None) -> None:
        if root is None:
            from backend.bible_study.paths import cuv_dir

            root = cuv_dir()
        self.root = Path(root)
        self._chapters: dict[tuple[str, int], dict[str, str]] = {}

    def chapter(self, book: str, number: int) -> dict[str, str]:
        key = (book.upper(), number)
        if key not in self._chapters:
            try:
                self._chapters[key] = json.loads((self.root / key[0] / f"{number}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._chapters[key] = {}
        return self._chapters[key]

    def verses(self, slug: str) -> list[tuple[str, set[str]]]:
        from backend.api.scripture import parse_reference

        ref = parse_reference(slug)
        if not ref:
            return []
        chapter = self.chapter(ref["slug_book"], ref["chapter"])
        book = slug.split("-")[0]
        return [(f"{book}-{ref['chapter']}-{n}", _bigrams(chapter.get(str(n), "")))
                for n in range(ref["start"], ref["end"] + 1)]


def reads_scripture(text: str, slug: str, bible: Bible) -> bool:
    verses = [verse for _, verse in bible.verses(slug)]
    if len(verses) > 1:
        union: set[str] = set()
        for v in verses:
            union.update(v)
        verses.append(union)
    stripped = re.sub(r"[（(][^）)]*[）)]", "", text)
    candidates_text = (text, stripped) if stripped != text else (text,)
    for candidate in candidates_text:
        if any(_is_reading(sample, verse) for sample in _reading_samples(candidate) for verse in verses):
            return True
        # Long spoken sentences without quotation marks can still contain a verbatim verse clause
        # (e.g. U18 S0111 ending with 12/12 exact CUV bigrams) or read a multi-verse passage in
        # Greek word order (e.g. U17 S0058 with 41 matching bigrams at 62% share). Because `slug`
        # was already selected for this slide, require high overlap to avoid incidental matches.
        full = _bigrams(candidate)
        if any(len(full & verse) >= 20 and _share(full, verse) >= 0.55 for verse in verses):
            return True
    if not re.search(r"…+|\.{3,}", text):
        clauses = [c for c in re.split(r"[，、。；：？！]+", text) if c.strip()]
        for i, clause in enumerate(clauses):
            cb = _bigrams(clause)
            if len(cb) >= 8 and any(len(cb & verse) >= 8 and _share(cb, verse) >= 0.80 for verse in verses):
                return True
            # A spoken reference or intro prefix (e.g. 「第一章19節，羅馬書一章19節，神的事人所能知道的，原顯明在人心裏。」)
            # can precede an unquoted multi-clause verbatim reading.
            if i > 0:
                tail = _bigrams("".join(clauses[i:]))
                if len(tail) >= 10 and any(len(tail & verse) >= 10 and _share(tail, verse) >= 0.70 for verse in verses):
                    return True
        # Explicit spoken quote intro (e.g. 「羅馬第二章第六節告訴我們說，我們已經在罪上死了」)
        # followed by a shorter core verse clause (Romans 7 U08 S0106).
        for m in re.finditer(r"(?:告訴我們|這裏|這裡|聖經|經上|經文|保羅|耶穌)說[，,：:]\s*([^。？！]+)", text):
            qb = _bigrams(m.group(1))
            if len(qb) >= 5 and any(len(qb & verse) >= 5 and _share(qb, verse) >= 0.60 for verse in verses):
                return True
    return False


def evaluate(
    slides: list[dict[str, Any]],
    kept: list[dict[str, Any]],
    *,
    candidates: list[str],
    bible: Bible | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """逐句的自評。candidates 是他可能在念的經文（slug），通常是本堂投影片與 Evidence 用到的各章。

    回 {"problems": [...], "checked_sentences": n}；problems 會被當成程序核對不通過。"""
    bible = bible or Bible()
    lines = chapter_slides.sentences(kept)
    order = {line["id"]: i for i, line in enumerate(lines)}
    pool = [verse for slug in candidates for verse in bible.verses(slug)]
    problems = diagram_problems(slides, lines, context or {})
    for i, line in enumerate(lines):
        slide = next((s for s in reversed(slides) if order.get(s["first"], 10 ** 9) <= i), None)
        if slide is None:
            continue
        shown = [v for item in slide.get("scriptures", []) if order.get(item["sentence"], 10 ** 9) <= i
                 for v in bible.verses(item["slug"])]
        shown_by_chapter: dict[str, set[str]] = {}
        for v_slug, v_pairs in shown:
            parts = v_slug.split("-")
            if len(parts) >= 2:
                shown_by_chapter.setdefault(f"{parts[0]}-{parts[1]}", set()).update(v_pairs)
        next_shown_ranges = [
            set().union(*(v_pairs for _, v_pairs in vs))
            for item in slide.get("scriptures", [])
            if order.get(item["sentence"], 10 ** 9) == i + 1
            and (vs := bible.verses(item["slug"]))
        ]
        missing = set()
        for pairs in _reading_samples(line["text"]):
            best = max((v for v in pool if _is_reading(pairs, v[1])),
                       key=lambda v: _share(pairs, v[1]), default=None)
            if best and not (
                any(_share(pairs, verse) >= SHOWN_SHARE for _, verse in shown)
                or any(_share(pairs, ch_pairs) >= SHOWN_SHARE for ch_pairs in shown_by_chapter.values())
                or any(_share(pairs, nxt_pairs) > _share(pairs, best[1]) for nxt_pairs in next_shown_ranges)
            ):
                missing.add(best[0])
        for slug in sorted(missing):
            problems.append(f"{slide['title']}（{line['id']}）: 他在念 {slug}，畫面沒有顯示這節經文")
        spoken_only = re.sub(r"（註：[^）]*）", "", line["text"])
        spoken_only = _EDITORIAL_ORIGINAL_GLOSS.sub("", spoken_only)
        if _ORIGINAL_SCRIPT.search(spoken_only) or _EXPLAINS_ORIGINAL.search(spoken_only):
            notes = [n for n in slide.get("inline_notes", []) if n.get("original") or n.get("explanation")]
            translits = _greek_transliterations(spoken_only)
            mentioned = any(
                _ORIGINAL_SCRIPT.search(p["text"])
                or _GRAMMAR_WORDS.search(p["text"])
                or "原" in p["text"]
                or _mentions_transliteration(p["text"], translits)
                for p in slide["points"]
            )
            if not notes and not mentioned:
                problems.append(f"{slide['title']}（{line['id']}）: 他在講原文或文法，這一張沒有原文註解或相應要點")
    return {"problems": problems, "checked_sentences": len(lines)}


def diagram_problems(slides: list[dict], lines: list[dict], context: dict) -> list[str]:
    """Check the saved diagram choices and require golden diagrams in retained scope."""
    from backend.pipeline.chapter_slide_cases import diagrams_for_lecture

    timings = None
    if "diagram_spans" in context:
        from backend.pipeline.chapter_slide_diagram_timing import project_plan

        timings, problems = project_plan(slides, context["diagram_spans"])
        if problems:
            return problems
    try:
        placed = chapter_slides.timed_diagrams(slides, lines, context, timings)
    except ValueError as exc:
        return [str(exc)]
    if timings is not None:
        return []
    if context.get("diagram_contract") != "claim-bound.v1":
        return []
    by_sentence = {line["id"]: line["start"] for line in lines}
    problems = []
    for case in diagrams_for_lecture(context.get("lecture", "")):
        for claim in context.get("claims", []):
            if claim["claim_id"].rsplit("-", 1)[-1] != case["claim"]:
                continue
            said = [claim.get("stated")] + [sentence for step in claim.get("evidence_steps", [])
                                             for anchor in step.get("anchors", []) for sentence in anchor.get("sentences", [])]
            said = sorted({by_sentence[x] for x in said if x in by_sentence})
            if not said:
                continue
            wanted = {d["sha256"] for d in claim.get("diagrams", [])}
            shown = [d for d in placed.values() if d["sha256"] in wanted]
            # It must be on screen when he starts this argument, not when he sums it up.
            if not shown or min(d["at"] for d in shown) > said[0]:
                problems.append(f"論證圖缺漏或出場太晚：{case['claim']}（他從 {said[0]:.0f} 秒開始講這個論證）")
    return problems


def displayed_reading_sentences(slides, lines, *, bible=None):
    """A currently displayed verse carries the listener during actual Scripture reading.

    This does not excuse stale points while explaining a verse or stating a conclusion.
    Reuses the same conservative word-overlap detector as the Scripture Eval.
    """
    bible = bible or Bible()
    reading = set()
    for line in lines:
        slide = next((s for s in reversed(slides) if s['first'] <= line['id']), None)
        shown = [v for item in (slide or {}).get('scriptures', []) if item['sentence'] <= line['id']
                 for v in bible.verses(item['slug'])]
        pairs = _bigrams(line['text'])
        if any(_is_reading(pairs, verse) for _, verse in shown):
            reading.add(line['id'])
    return reading


def candidate_chapters(slides: list[dict[str, Any]], context: dict[str, Any] | None) -> list[str]:
    """他可能在念的經文：投影片和 Evidence 用到的每一章，整章都算（念到別節也認得出來）。"""
    from backend.api.scripture import parse_reference

    slugs = [item["slug"] for slide in slides for item in slide.get("scriptures", [])]
    for claim in (context or {}).get("claims", []):
        for step in claim.get("evidence_steps", []):
            slugs += step.get("scriptures", [])
    chapters = []
    for slug in slugs:
        ref = parse_reference(slug)
        if ref:
            whole = f"{slug.split('-')[0]}-{ref['chapter']}-1-200"
            if whole not in chapters:
                chapters.append(whole)
    return chapters


_PUBLISHED_SUBUNIT_SCRIPTURE_V1 = (
    "核對成品實際顯示的經文。每一節讀出或幾乎逐字引用的經文都應顯示，只有提及範圍的經節不作逐字讀出。"
)
SEMANTIC_SCHEMA_VERSION = "chapter-slide-semantic-eval.v1"
SEMANTIC_CRITERIA = {
    "faithfulness": "標題與要點保留原文的說話者、否定、限定及因果。每個實質意思必須有原文支持。標題是整張的摘要，可概括本張稍後才講出的答案、結論或故事結果；核對本張全部原文。這是口語講課，不是法律條文：只有改變了他的判斷才算不忠實；措辭、語氣或「很多人／有人」這類程度差異不算錯。",
    "coverage": (
        "標題涵蓋本張共同主題。" + chapter_slides.ARGUMENT_COVERAGE_RULES
        + "有承重推論時，通過要指出實際表達該推論的要點；可引用相鄰張的要點。"
          "不通過要指出原文句號、漏掉的推理關係，以及它支持哪個結論。跨張接續查一次，在應承接結論的張報告。"
    ),
    "timing": "核對定時要點的過早和過晚。他已開始講某一點卻等幾句才出現，報出應移到哪一句。要點的全部意思須在錨點已講出。按原文檢查故事結果、限定語及複合要點。標題概括整張，以忠實和完整兩項檢查。",
    "scripture": (
        _PUBLISHED_SUBUNIT_SCRIPTURE_V1
        + "核對節號與經文內容時，以 scripture_texts 附載的本地和合本經文為準，勿憑記憶改判節號。"
    ),
}


ILLUSTRATION_COVERAGE = (
    "生活類比或例證緊接著已講清的主論證時，看前一張與本張。"
    "若前一張的標題或要點已交代主要理由和結論，本張用簡短要點標示類比即可。"
    "讓原聲補充類比中逐一對應的人物、原因及例子細節。"
    "只有類比承擔了其他要點沒有交代的必要推理，或簡寫使類比的意思改變，才判不通過。"
)


_PUBLISHED_SUBUNIT_COVERAGE_V1 = (
    "只問一邊聽原聲、一邊看投影片的人，能否跟上本張的主線。"
    "標題和要點要保留教授的主要回答、必要條件、否定、對比，以及省略後會改變意思或讓推論難以跟上的一步。"
    "判定缺漏前，說出讀者會因此誤解什麼，或在哪一步無法跟上。說不出具體影響就通過。"
    "只需一個足夠的理由或例證，就不要求逐一交代其餘同向例證、故事鋪陳、重述或原聲已說清的細節。"
    "必要推論可由一句話或相鄰兩張清楚表達；不以字數、條數、連接詞或能否重建全段逐字稿判定。"
    "若額外文字令主要回答難以辨認，指出哪個無關或重複的要點蓋過主線，優先建議刪減。"
    "逐張檢查還要看標題、焦點和規劃漏掉的重點。已在指定推論的判定報告的同一缺口，不再重複報。"
)

SUBUNIT_COVERAGE = (
    _PUBLISHED_SUBUNIT_COVERAGE_V1 + chapter_slide_arguments.EXPLICIT_PREMISE_RULE + ILLUSTRATION_COVERAGE
)


OWNER_RULES = [
    "負責人已裁定的條件（owner_rulings）優先於一般規則；不要建議違反它們的改法。",
    "論證圖由程序在他開始講該論證時顯示，不算提前講出答案；負責人 2026-11-18 指出圖等到歸納句才出現是太晚。不要建議把圖移後或拆到別張。",
]


# The subunit faithfulness wording before 2026-12-01. A receipt written before criteria were stored in
# the run (published chapters 5–6) is judged against the wording it was written under; changing the
# current wording must not make those published decks fail (production returned 409 for 太5 and 太6).
_PUBLISHED_SUBUNIT_FAITHFULNESS_V1 = (chapter_slide_arguments.BOUNDARY
            + "簡寫時要保留原來的對象和適用範圍。故事裏對某個人說的話，若成品去掉對象寫成普遍訓誡，"
              "或把它升成標題讓人誤認為是教授在這裏的教導，須按忠實不通過。核對原話有沒有把它普遍化。"
              "省掉可省的細節不會放寬忠實度。"
              "口語若省略主語、對象或範圍，核對成品有沒有把不明確的指涉寫成定論。"
              "說明哪一句及哪個詞的範圍不清，不用別段代替本張原話，也不要求作者改成相反的定論。"
              "保留本張明確說到的解釋或限制，可以通過；未覆蓋的確定內容另由完整度檢查。")

def _scripture_texts(slides: list[dict], bible: Bible | None = None) -> dict[str, str]:
    """Resolve the local CUV text actually rendered for every scripture slug on `slides`."""
    from backend.api.scripture import parse_reference

    slugs: list[str] = []
    seen: set[str] = set()
    for slide in slides:
        for item in slide.get("scriptures", []):
            slug = item.get("slug") if isinstance(item, dict) else None
            if isinstance(slug, str) and slug and slug not in seen:
                seen.add(slug)
                slugs.append(slug)
    if not slugs:
        return {}
    bible = bible or Bible()
    texts: dict[str, str] = {}
    for slug in slugs:
        ref = parse_reference(slug)
        if not ref:
            continue
        chapter = bible.chapter(ref["slug_book"], ref["chapter"])
        if ref["start"] == ref["end"]:
            verse = chapter.get(str(ref["start"]), "").strip()
            if verse:
                texts[slug] = verse
        else:
            lines = [
                f"{n} {chapter.get(str(n), '').strip()}"
                for n in range(ref["start"], ref["end"] + 1)
                if chapter.get(str(n), "").strip()
            ]
            if lines:
                texts[slug] = "\n".join(lines)
    return texts


def _scoped_scripture_texts(all_texts: dict[str, str] | None, slides: list[dict]) -> dict[str, str]:
    if not all_texts:
        return {}
    needed = {
        item.get("slug")
        for slide in slides
        for item in slide.get("scriptures", [])
        if isinstance(item, dict) and item.get("slug")
    }
    return {slug: text for slug, text in all_texts.items() if slug in needed}


def semantic_packet(slide_record: dict, selection: dict) -> dict:
    """Send the displayed slides, the exact source, the argument context and the owner's rulings together."""
    from backend.pipeline.chapter_slide_cases import cases_for, resolve_cases

    source = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
    context = slide_record.get("claim_context") or {}
    rulings = resolve_cases(cases_for(slide_record["lecture"], context=context), source, partial=context.get("scope") == "subunit")
    slides = slide_record["slides"]
    if (timings := slide_record.get("diagram_timing")) is not None:
        # The reviewer sees the same diagrams and sentence anchors as the player.
        chapter_slides.timed_diagrams(slides, source, context, timings)
        slides = [{**{k: v for k, v in slide.items() if k != "diagram_ref"},
                   **({"diagram_ref": timings[slide["first"]]["sha256"],
                       "diagram_sentence": timings[slide["first"]]["sentence"]}
                      if timings.get(slide["first"], {}).get("sentence") else {})}
                  for slide in slides]
    inferences = chapter_slide_arguments.review_requirements(context, source, slides)
    inferences = chapter_slide_arguments.apply_adjacent_repeats(
        inferences, slides, slide_record.get(chapter_slide_arguments.CONFIRMED_REPEATS_KEY))
    if chapter_slide_arguments.BINDINGS_KEY in slide_record:
        inferences = chapter_slide_arguments.bind_points(
            inferences, slides, slide_record[chapter_slide_arguments.BINDINGS_KEY],
            spread_ok=(context or {}).get("scope") == "subunit")
    if chapter_slide_point_timing.PLAN_KEY in slide_record:
        plan = chapter_slide_point_timing.verified_plan(slide_record, source)
        moves = {row["from"]: row["to"] for row in plan["adjustments"]}
        slides = chapter_slide_point_timing.apply_adjustments(slides, source, plan["adjustments"])
        inferences = [
            {**route, "writer_points": [moves.get(sid, sid) for sid in route["writer_points"]]}
            if "writer_points" in route else route for route in inferences
        ]
    criteria = dict(SEMANTIC_CRITERIA)
    if context.get("scope") == "subunit":
        criteria.pop("timing")
        criteria["coverage"] = SUBUNIT_COVERAGE
        criteria["faithfulness"] += (chapter_slide_arguments.BOUNDARY
            + "簡寫時要保留原來的對象和適用範圍。故事裏對某個人說的話，若成品去掉對象寫成普遍訓誡，"
              "或把它升成標題讓人誤認為是教授在這裏的教導，須按忠實不通過。核對原話有沒有把它普遍化。"
              "省掉可省的細節不會放寬忠實度。"
              "生活類比、個人經歷和順口帶過的數字，只要成品沒有改變它在論證中的作用，細節不精確、"
              "沒寫出人物或數字來源都不算錯，不要為它要求補上對象、數字或範圍。"
              "要點若壓縮成只剩關鍵詞、單獨看不出誰對誰做了什麼或推論缺了連接（如「定罪死讀」），"
              "讀者可能誤解，須指出並說明該怎麼補全。"
              "口語若省略主語、對象或範圍，核對成品有沒有把不明確的指涉寫成定論。"
              "只有在這個指涉的不同讀法會讓讀者支持或反駁的判斷不同時才算錯；"
              "兩種讀法都合理、成品採其中一種而他的論點不變的，不算（U05 的「你們根本不懂禁食」"
              "是對發問的猶太人說的，寫成「猶太人不懂禁食」不改變他的判斷）。"
              "說明哪一句及哪個詞的範圍不清，不用別段代替本張原話，也不要求作者改成相反的定論。"
              "保留本張明確說到的解釋或限制，可以通過；未覆蓋的確定內容另由完整度檢查。")
    required_points = [{"slide_containing_sentence": case["at"], "requirement": case["why"]}
                       for case in rulings if case["kind"] == "required_point"]
    scripture_texts = _scripture_texts(slides)
    return {
        "lecture": slide_record["lecture"],
        "criteria": criteria,
        **({"argument_requirements": inferences} if inferences else {}),
        "owner_rules": [*OWNER_RULES, *(
            ["required_slide_points 是整張投影片的承重要求。slide_containing_sentence 只用來找到投影片。"
             "可以用不同要點分別呈現對照兩端。按原聲依次顯示，不要求同一句或同一要點同時寫出兩端。"]
            if required_points else [])],
        "owner_rulings": [{k: case[k] for k in ("kind", "at", "from", "to", "pattern", "why") if k in case}
                          for case in rulings if case["kind"] != "required_point"],
        **({"required_slide_points": required_points} if required_points else {}),
        "source": source,
        "claims": [
            {**claim, "diagrams": [{k: v for k, v in d.items() if k != "svg"} for d in claim.get("diagrams", [])]}
            for claim in (slide_record.get("claim_context") or {}).get("claims", [])
        ],
        **({"scripture_texts": scripture_texts} if scripture_texts else {}),
        "slides": slides,
    }


WINDOW_SLIDES = 8
WINDOW_MAX_BYTES = 165_000
MAX_EVAL_WORKERS = 3
WINDOW_NOTE = ("這次只驗收 slides 裡列出的投影片。context_slides 是前後或被論證引用的其他張，"
               "只供對照前後文，不要為它們給任何判定。")


def _packet_bytes(payload: dict) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _build_window(
    packet: dict,
    slides: list[dict],
    start: int,
    end: int,
    *,
    scope_claims: bool = True,
    span_mode: str = "slides",
) -> dict:
    window = slides[start:end]
    firsts = {slide["first"] for slide in window}
    routes = [route for route in packet.get("argument_requirements", []) if route["conclusion_slide"] in firsts]
    cited = {first for route in routes for first in route.get("source_slides", {}).values()}
    reference = [slide for slide in slides
                 if slide["first"] not in firsts
                 and (slide in slides[max(start - 1, 0):start] or slide in slides[end:end + 1]
                      or slide["first"] in cited)]
    shown = [*window, *reference]
    needed = {sid for route in routes for sid in route.get("source_sentences", [])}
    if span_mode == "envelope":
        low, high = min(s["first"] for s in shown), max(s["last"] for s in shown)
        window_source = [line for line in packet["source"] if low <= line["id"] <= high or line["id"] in needed]
    else:
        spans = [(s["first"], s["last"]) for s in shown]
        window_source = [
            line for line in packet["source"]
            if line["id"] in needed or any(a <= line["id"] <= b for a, b in spans)
        ]
    window_sids = {line["id"] for line in window_source}
    cited_sources = {pt.get("source") for s in shown for pt in s.get("points", []) if pt.get("source")}
    window_claims = None
    if scope_claims and isinstance(packet.get("claims"), list):
        window_claims = [
            claim for claim in packet["claims"]
            if claim.get("claim_id") in cited_sources
            or claim.get("stated") in window_sids
            or any(sid in window_sids for p in claim.get("own_passages", []) for sid in p.get("sentences", []))
            or any(
                step.get("evidence_step_id") in cited_sources
                or any(sid in window_sids for a in step.get("anchors", []) for sid in a.get("sentences", []))
                for step in claim.get("evidence_steps", [])
            )
        ]
    window_scripture_texts = _scoped_scripture_texts(packet.get("scripture_texts"), shown)
    return {
        **{key: value for key, value in packet.items()
           if key not in ("argument_requirements", "source", "slides", "scripture_texts", *(() if not scope_claims else ("claims",)))},
        **({"claims": window_claims} if window_claims is not None else {}),
        **({"argument_requirements": routes} if routes else {}),
        **({"scripture_texts": window_scripture_texts} if window_scripture_texts else {}),
        "source": window_source,
        "slides": window,
        "context_slides": reference,
    }


def review_windows(
    packet: dict,
    size: int = WINDOW_SLIDES,
    *,
    scope_claims: bool = True,
    max_bytes: int | None = WINDOW_MAX_BYTES,
    span_mode: str = "slides",
) -> list[dict]:
    """Split a long or byte-heavy unit into consecutive review windows.

    Each window judges its own slides. The neighbouring slides and any slide a planned inference
    cites are shown for reference only. A unit of `size` slides or fewer stays one review unless
    its serialized JSON exceeds `max_bytes` (staying under CLI prompt-size limits)."""
    slides = packet["slides"]
    if len(slides) <= 1:
        return []
    oversized_single = max_bytes is not None and _packet_bytes(packet) > max_bytes
    if len(slides) <= size and not oversized_single:
        return []

    def _split(start: int, end: int) -> list[dict]:
        win = _build_window(packet, slides, start, end, scope_claims=scope_claims, span_mode=span_mode)
        if max_bytes is not None and (end - start) > 1 and _packet_bytes(win) > max_bytes:
            mid = start + (end - start) // 2
            return [*_split(start, mid), *_split(mid, end)]
        return [win]

    if len(slides) <= size:
        mid = len(slides) // 2
        return [*_split(0, mid), *_split(mid, len(slides))]

    windows: list[dict] = []
    for start in range(0, len(slides), size):
        end = min(start + size, len(slides))
        windows.extend(_split(start, end))
    return windows


def semantic_slide_sha256(slide_path: Path) -> str:
    return _semantic_record_sha256(json.loads(slide_path.read_text()))


def _semantic_record_sha256(record: dict) -> str:
    # The publisher adds transaction metadata after Eval. Bind everything the
    # evaluator read, including normalized and original slides and context.
    material = {k: v for k, v in record.items() if k != "publication"}
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _checked_point_adjustments(record, source, points):
    """Validate historical receipts produced before timing became a preparation step."""
    from backend.pipeline.chapter_slide_cases import cases_for, check_cases
    from backend.pipeline.chapter_slide_point_timing import apply_adjustments, timing_adjustments

    slides = record["slides"]
    adjustments = timing_adjustments(slides, source, points)
    if adjustments and check_cases(apply_adjustments(slides, source, adjustments),
                                   cases_for(record["lecture"]), source, partial=True):
        return []
    return adjustments


def _model_checks(raw):
    """Recover the review decisions from the saved provider response."""
    if "windows" in raw:
        return [row for window in raw["windows"] for row in _model_checks(window)]
    if "inherited_checks" in raw:
        inherited = raw["inherited_checks"]
        if not isinstance(inherited, list) or not all(isinstance(row, dict) for row in inherited):
            raise ValueError("Inherited review checks must be a list of decisions")
        delta = _model_checks(raw["delta_response"]) if raw.get("delta_response") is not None else []
        return [*inherited, *delta]
    if "stdout" in raw:
        envelope = json.loads(raw["stdout"])
        if envelope.get("is_error"):
            raise ValueError("Review transport returned an error")
        raw = envelope["structured_output"]
        if isinstance(raw, str):
            raw = json.loads(raw)
    elif "structured_output" in raw:
        status = raw.get("status")
        if raw.get("is_error") or (status is not None and str(status).lower() not in ("completed", "success")):
            raise ValueError("Review transport returned an error")
        raw = raw["structured_output"]
        if isinstance(raw, str):
            raw = json.loads(raw)
    elif "content" in raw:
        if raw.get("stop_reason") != "end_turn":
            raise ValueError("Review transport returned an incomplete answer")
        raw = json.loads("".join(block["text"] for block in raw["content"] if block["type"] == "text"))
    checks = raw["checks"]
    if not isinstance(checks, list) or not all(isinstance(row, dict) for row in checks):
        raise ValueError("Review response does not contain checks")
    return checks


#: A point shown less than this many seconds before he says it is reported, not rejected
#: (owner 2026-12-01: U15 lecture 2, 14 s early). The point-timing evidence keeps the seconds.
EARLY_TOLERANCE = 20.0


def _assemble_checks(slides, checks, timing):
    if timing is None:
        return checks
    expected = {(slide["first"], i): point["sentence"]
                for slide in slides for i, point in enumerate(slide.get("points", []))}
    seen = set()
    failures = {}
    reminders = {}
    corrected = {(row["slide"], row["point"])
                 for key in ("adjustments", "owner_locks") for row in timing.get(key, [])}
    for point in timing["points"]:
        key = (point["slide"], point["point"])
        if (key not in expected or key in seen or point["sentence"] != expected[key]
                or point["status"] not in {"correct", "early", "late", "unresolved"}
                or not isinstance(point["evidence"], str) or not point["evidence"].strip()):
            raise ValueError("Invalid point timing evidence")
        seen.add(key)
        mild = (point["status"] == "early" and key not in corrected
                and abs(point.get("delta_seconds") or EARLY_TOLERANCE) < EARLY_TOLERANCE)
        if mild:
            reminders.setdefault(point["slide"], []).append("提醒（不退回）：" + point["evidence"])
        elif point["status"] != "correct" and key not in corrected:
            failures.setdefault(point["slide"], []).append(point["evidence"])
    if seen != set(expected):
        raise ValueError("Point timing evidence does not cover every point")
    if any(row["criterion"] == "timing" for row in checks):
        # Older receipts obtained a title timing verdict from Opus, then
        # attached point findings without clearing any of those verdicts.
        return [
            {**row, "passed": False, "evidence": "\n".join(
                ([] if row["passed"] else [row["evidence"]]) + failures[row["slide"]])}
            if row["criterion"] == "timing" and row["slide"] in failures else row
            for row in checks
        ]
    return checks + [
        {"slide": slide["first"], "criterion": "timing", "passed": slide["first"] not in failures,
         "evidence": "\n".join(failures.get(slide["first"], []) + reminders.get(slide["first"], []))
                     or "逐條要點時間核對通過。"}
        for slide in slides
    ]


def _diagram_timing_problems(record):
    from backend.pipeline.chapter_slide_diagram_timing import project_plan

    context = record.get("claim_context") or {}
    if "diagram_spans" not in context:
        return []
    timings, problems = project_plan(record["slides"], context["diagram_spans"])
    if problems:
        return problems
    if record.get("diagram_timing") != timings:
        return ["Diagram timing does not match the recorded explanation span"]
    return []


def _receipt_checks(rows, expected):
    seen = set()
    problems = []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return ["Semantic Eval checks must be a list of decisions"]
    for row in rows:
        key = (row.get("slide"), row.get("criterion"))
        if (key not in expected or key in seen or not isinstance(row.get("passed"), bool)
                or not isinstance(row.get("evidence"), str) or not row["evidence"].strip()):
            return ["Semantic Eval has a duplicate, unknown or incomplete check"]
        seen.add(key)
        if not row["passed"]:
            problems.append(f"{key[0]} {key[1]}: {row['evidence']}")
    if seen != expected:
        problems.append("Semantic Eval must cover each criterion for every slide")
        if any(criterion.startswith("argument-") for _, criterion in expected - seen):
            problems.append("Semantic Eval must check each planned inference on its conclusion slide")
    return problems


def semantic_eval_problems(slide_path: Path, selection_path: Path, receipt_path: Path, *,
                           published_legacy_sha256s=(), allow_published_policy=False) -> list[str]:
    """Read the single per-candidate semantic Eval with no model call."""
    from backend.pipeline.chapter_exposition import file_sha256

    try:
        result = json.loads(receipt_path.read_text())
    except (OSError, ValueError):
        return ["Missing or unreadable semantic Eval for this slide version"]
    if (not isinstance(result, dict) or result.get("schema_version") != SEMANTIC_SCHEMA_VERSION
            or result.get("slides_sha256") != semantic_slide_sha256(slide_path)
            or result.get("selection_sha256") != file_sha256(selection_path)):
        return ["Semantic Eval belongs to a different slide version or source selection"]
    record = json.loads(slide_path.read_text())
    if published_legacy_sha256s and file_sha256(receipt_path) in published_legacy_sha256s:
        # These exact receipts were already accepted in production before
        # saved provider responses became mandatory. Replay that contract
        # only for those published decks; new candidates take the path below.
        expected = {(s["first"], key) for s in record["slides"] for key in SEMANTIC_CRITERIA}
        return _receipt_checks(result.get("checks"), expected)
    # Owner 2026-11-18: a receipt the slide builder wrote by hand, reusing an older
    # verdict (「沿用…該項未變」), passed a point that appeared 12 s late. Only a
    # recorded run of a different model than the one that wrote the slides counts.
    run = result.get("run")
    if (not isinstance(run, dict) or not run.get("model") or "raw_response" not in run
            or run.get("raw_sha256") != _raw_sha256(run["raw_response"])):
        return ["Semantic Eval was not produced by a recorded model run (chapter_slide_eval --run)"]
    if run["model"] == record.get("model"):
        return [f"Semantic Eval must use a different model than the slides ({record.get('model')})"]
    if "baseline_eval_sha256" in result:
        return ["Semantic Eval must judge every slide in this run, not reuse an earlier verdict"]
    context = record.get("claim_context") or {}
    verified = context.get("verified_scriptures", [])
    if verified:
        from backend.api.scripture import parse_reference

        displayed = {}
        for slide in record["slides"]:
            for item in slide.get("scriptures", []):
                displayed.setdefault(item["sentence"], []).append(parse_reference(item["slug"]))
        for item in verified:
            wanted = parse_reference(item["slug"])
            if not any(chapter_slides.scripture_covers(ref, wanted) for ref in displayed.get(item["sentence"], [])):
                return ["Verified scripture is missing from its recorded source sentence"]
    if diagram_problems := _diagram_timing_problems(record):
        return diagram_problems
    timing = result.get("point_timing")
    if timing is not None and not isinstance(timing, dict):
        return ["Missing or invalid recorded review or point timing evidence"]
    if chapter_slide_point_timing.PLAN_KEY in record:
        try:
            selection = json.loads(selection_path.read_text())
            source = chapter_slides.sentences(chapter_slides.kept_pieces(selection))
            plan = chapter_slide_point_timing.verified_plan(record, source)
            packet = semantic_packet(record, selection)
            base_packets = [packet]
            if allow_published_policy and "scripture_texts" in packet:
                # Receipts written before scripture_texts was attached to the packet still verify.
                base_packets.append({k: v for k, v in packet.items() if k != "scripture_texts"})
            variants = list(base_packets)
            if allow_published_policy and context.get("scope") == "subunit":
                # A policy wording change does not invalidate reviewed content.
                # The rest of the packet and the raw verdicts still have to match.
                stored = run.get("criteria")
                if stored is not None:
                    options = [stored]
                else:
                    # Written before the criteria were stored in the run: judge it against the wording
                    # it was written under (the 12-01 faithfulness wording changed; published decks
                    # of 太5–6 must keep opening), with the older coverage/scripture wordings as a last resort.
                    faithfulness = (SEMANTIC_CRITERIA["faithfulness"] + _PUBLISHED_SUBUNIT_FAITHFULNESS_V1,
                                    packet["criteria"]["faithfulness"])
                    coverage = (packet["criteria"]["coverage"], _PUBLISHED_SUBUNIT_COVERAGE_V1)
                    scripture = (packet["criteria"]["scripture"], _PUBLISHED_SUBUNIT_SCRIPTURE_V1)
                    options = [{**packet["criteria"], "faithfulness": f, "coverage": c, "scripture": s}
                               for f in faithfulness for c in coverage for s in scripture]
                variants += [{**base, "criteria": criteria} for base in base_packets for criteria in options
                             if isinstance(criteria, dict) and criteria.keys() == packet["criteria"].keys()
                             and all(isinstance(value, str) and value.strip() for value in criteria.values())]
            if timing != plan or run.get("packet_sha256") not in {_raw_sha256(v) for v in variants}:
                return ["Semantic Eval does not match the frozen timing or review packet"]
            if "window_packets" in run:
                # The windows are derived from the frozen packet; recompute them, never trust the receipt.
                matched = next(v for v in variants if _raw_sha256(v) == run["packet_sha256"])
                allowed_windows = (
                    [_raw_sha256(w) for w in review_windows(matched, scope_claims=True, max_bytes=WINDOW_MAX_BYTES, span_mode="slides")],
                    [_raw_sha256(w) for w in review_windows(matched, scope_claims=True, max_bytes=WINDOW_MAX_BYTES, span_mode="envelope")],
                    [_raw_sha256(w) for w in review_windows(matched, scope_claims=True, max_bytes=None, span_mode="envelope")],
                    [_raw_sha256(w) for w in review_windows(matched, scope_claims=False, max_bytes=None, span_mode="envelope")],
                )
                if run["window_packets"] not in allowed_windows:
                    return ["Semantic Eval windows do not match the frozen review packet"]
        except (OSError, ValueError, KeyError, TypeError):
            return ["Missing or invalid frozen point timing evidence"]
    elif "point_timing_adjustments" in record or (timing is not None and "adjustments" in timing):
        try:
            source = chapter_slides.sentences(chapter_slides.kept_pieces(json.loads(selection_path.read_text())))
            saved = record.get("point_timing_adjustments", [])
            if saved != timing["adjustments"] or saved != _checked_point_adjustments(record, source, timing["points"]):
                return ["Point timing adjustments do not match the recorded results"]
        except (ValueError, KeyError, TypeError):
            return ["Missing or invalid point timing adjustment evidence"]
    expected = {(s["first"], key) for s in record["slides"] for key in SEMANTIC_CRITERIA}
    if chapter_slide_arguments.PLAN_KEY in context:
        try:
            source = chapter_slides.sentences(chapter_slides.kept_pieces(json.loads(selection_path.read_text())))
            inferences = chapter_slide_arguments.review_requirements(context, source, record["slides"])
            inferences = chapter_slide_arguments.apply_adjacent_repeats(
                inferences, record["slides"], record.get(chapter_slide_arguments.CONFIRMED_REPEATS_KEY))
            if chapter_slide_arguments.BINDINGS_KEY in record:
                chapter_slide_arguments.bind_points(
                    inferences, record["slides"], record[chapter_slide_arguments.BINDINGS_KEY],
                    spread_ok=(context or {}).get("scope") == "subunit")
            expected.update((route["conclusion_slide"], route["id"]) for route in inferences)
        except (OSError, ValueError, TypeError, KeyError):
            return ["Missing or invalid source-bound argument requirements"]
    rows = result.get("checks")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return ["Semantic Eval checks must be a list of decisions"]
    try:
        raw_checks = _model_checks(run["raw_response"])
        if context.get("scope") == "subunit" and timing is None:
            return ["Missing point timing evidence for subunit"]
        replayed = _assemble_checks(record["slides"], raw_checks, timing)
        key = lambda row: (row["slide"], row["criterion"])
        if sorted(rows, key=key) != sorted(replayed, key=key):
            return ["Semantic Eval verdicts differ from the recorded review and point timing evidence"]
    except (AttributeError, KeyError, TypeError, ValueError):
        return ["Missing or invalid recorded review or point timing evidence"]
    problems = _receipt_checks(rows, expected)
    if "adjustments" in result.get("point_timing", {}):
        from backend.pipeline.chapter_slide_point_timing import apply_adjustments

        source = chapter_slides.sentences(chapter_slides.kept_pieces(json.loads(selection_path.read_text())))
        placed = apply_adjustments(record["slides"], source, record.get("point_timing_adjustments"))
        if record.get("point_anchor_basis") == "evidence":
            from backend.pipeline.chapter_slide_cases import cases_for, check_cases

            problems.extend(check_cases(placed, cases_for(record["lecture"], context=record.get("claim_context")),
                                          source, partial=True))
        for slide in placed:
            anchors = [point["sentence"] for point in slide.get("points", [])]
            # Two points on one sentence is reported by the runner (timing_notes), not rejected.
            if len(anchors) != len(set(anchors)) and context.get("scope") != "subunit":
                problems.append(f"{slide['first']} timing: 有兩條要點綁在同一句，須核對是否該合成完整的一條。")
    return problems


def semantic_eval_findings(slide_path: Path, selection_path: Path, receipt_path: Path, *,
                           published_legacy_sha256s=(), allow_published_policy=False) -> list[dict[str, str]]:
    """Return structured failed findings with severity (minor|major); missing severity fails closed to major."""
    problems = semantic_eval_problems(
        slide_path,
        selection_path,
        receipt_path,
        published_legacy_sha256s=published_legacy_sha256s,
        allow_published_policy=allow_published_policy,
    )
    if not problems:
        return []
    checks_by_key: dict[tuple[str, str], dict] = {}
    try:
        receipt = json.loads(receipt_path.read_text())
        for row in receipt.get("checks") or []:
            if isinstance(row, dict) and not row.get("passed", True):
                checks_by_key[(str(row.get("slide") or ""), str(row.get("criterion") or ""))] = row
    except (OSError, ValueError):
        checks_by_key = {}

    findings: list[dict[str, str]] = []
    for line in problems:
        matched_row = None
        slide = ""
        criterion = "program"
        evidence = line
        if ": " in line:
            head, body = line.split(": ", 1)
            parts = head.split(" ", 1)
            if len(parts) == 2 and (parts[0], parts[1]) in checks_by_key:
                slide, criterion = parts[0], parts[1]
                matched_row = checks_by_key[(slide, criterion)]
                evidence = body
        raw_sev = matched_row.get("severity") if matched_row else None
        severity = raw_sev if raw_sev in {"minor", "major"} else "major"
        findings.append({
            "slide": slide,
            "criterion": criterion,
            "severity": severity,
            "evidence": evidence,
        })
    return findings


def _raw_sha256(raw) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


SEMANTIC_SYSTEM = """你是獨立的投影片驗收者，不是寫投影片的人。使用者給你一堂講座的逐字稿（source，每句有編號和秒數）、論證脈絡（claims）、成品投影片（slides）和驗收標準（criteria）。
逐張、逐項按 criteria 判定，每張投影片的每一項都要給一筆：slide 填該張的 first，criterion 填標準名稱，passed 為是否通過，evidence 寫具體依據（句子編號與原文；不通過時寫應怎麼改）。
不要沿用任何先前的判定，全部重新看原文。
先讀 owner_rules 與 owner_rulings：負責人已裁定的條件優先，改法不得違反它們。
要點可以概括幾句原文。內容檢查要看完整論旨、限定和因果。子單元的逐條要點時間由另一步判定。"""


def with_run(receipt: dict, model: str = "evaluator-model", raw=None) -> dict:
    """Attach the model run record; the runner passes the model's raw response."""
    raw = raw if raw is not None else {"checks": receipt["checks"]}
    return {**receipt, "run": {"model": model, "raw_sha256": _raw_sha256(raw), "raw_response": raw}}


SEMANTIC_KIND = {"faithfulness": "忠實", "coverage": "漏掉重點", "timing": "出現時間", "scripture": "經文"}


def review_from_semantic(receipt: dict, slides_sha256: str) -> dict:
    """The failed semantic checks, in the review form the slide revision step reads."""
    findings = [{"slide": row["slide"], "kind": SEMANTIC_KIND.get(row["criterion"], "漏掉重點"), "problem": row["evidence"],
                 "fix": "按上面意見改；意見與原文不符時保留原樣並說明。"}
                for row in receipt["checks"] if not row["passed"]]
    return {"slides_sha256": slides_sha256, "blocking": bool(findings), "findings": findings,
            "source": "semantic-eval", "semantic_eval_raw_sha256": receipt["run"]["raw_sha256"]}


ARGUMENT_REVIEW_SYSTEM = """另外逐條驗收 argument_requirements，各加一筆 checks：
criterion 用該條 id，slide 用 conclusion_slide。evidence 指明原文句與實際顯示的要點。
argument_requirements 是待核對的推論，不是逐項逐字展示清單。沿用 coverage 的顯著性標準。
若顯示的文字已保留結論的意思和聽眾跟得上的因果，省掉重複的理由、旁枝例證或非必要的接句仍通過。
只有省略會讓聽眾得出不同意思、失去關鍵限定或看不懂重要跳步，才不通過；說清具體會誤讀什麼、卡在哪裏。
例如，已寫清禁的是藉起誓欺騙，就不必逐一羅列所有反駁全面禁誓的例證；只寫「不可起誓」讓人以為一律禁止，則不能通過。
source_slides 顯示理由、關係和結論各句在哪一張。可合寫，也可在相鄰張承接。
writer_points 是作者指給你的要點，核對文字的實質意思；位置正確本身不能證明推論已保留。
只在後一張才說出的內容不用搬到前一張；只寫在本張原文沒有支持它的其他張，不能算該結論已呈現。若缺的內容沒有原文支持，不要求作者補入。
逐張 coverage 查標題、焦點和規劃漏列的重點，不在兩欄重複報同一缺口。忠實仍獨立檢查。""" + "\n" + ILLUSTRATION_COVERAGE

def _reusable_passed_windows(
    previous_receipt_path: Path | None,
    *,
    model: str,
    criteria: dict[str, str],
) -> tuple[str | None, dict[str, tuple[Any, list[dict[str, Any]]]]]:
    """Return (prev_receipt_sha, {window_packet_sha: (raw_window, checks)}) for fully-passed windows."""
    if previous_receipt_path is None or not previous_receipt_path.is_file():
        return None, {}
    try:
        raw_bytes = previous_receipt_path.read_bytes()
        prev_sha = hashlib.sha256(raw_bytes).hexdigest()
        prev = json.loads(raw_bytes)
        prev_run = prev.get("run") or {}
        if prev_run.get("model") != model or prev_run.get("criteria") != criteria:
            return None, {}
        prev_hashes = prev_run.get("window_packets") or []
        prev_raw_windows = (prev_run.get("raw_response") or {}).get("windows") or []
        if not prev_hashes or len(prev_hashes) != len(prev_raw_windows):
            return None, {}
        reusable: dict[str, tuple[Any, list[dict[str, Any]]]] = {}
        for w_sha, w_raw in zip(prev_hashes, prev_raw_windows):
            w_checks = _model_checks(w_raw)
            if w_checks and all(row.get("passed") is True for row in w_checks):
                reusable[w_sha] = (w_raw, w_checks)
        return prev_sha, reusable
    except (OSError, ValueError, TypeError, KeyError):
        return None, {}


def _slide_eval_fingerprint(packet: dict, index: int) -> str:
    """Fingerprint one slide plus its local source, scoped claims, neighbor boundaries, and criteria."""
    slides = packet["slides"]
    slide = slides[index]
    first, last = slide["first"], slide["last"]
    own_source = [line for line in packet["source"] if first <= line["id"] <= last]
    own_sids = {line["id"] for line in own_source}
    cited_sources = {pt.get("source") for pt in slide.get("points", []) if pt.get("source")}
    own_claims = [
        claim for claim in (packet.get("claims") or [])
        if claim.get("claim_id") in cited_sources
        or claim.get("stated") in own_sids
        or any(sid in own_sids for p in claim.get("own_passages", []) for sid in p.get("sentences", []))
        or any(
            step.get("evidence_step_id") in cited_sources
            or any(sid in own_sids for a in step.get("anchors", []) for sid in a.get("sentences", []))
            for step in claim.get("evidence_steps", [])
        )
    ]
    payload = {
        "slide": slide,
        "source": own_source,
        "claims": own_claims,
        "prev_last": slides[index - 1]["last"] if index > 0 else None,
        "next_first": slides[index + 1]["first"] if index + 1 < len(slides) else None,
        "criteria": packet["criteria"],
    }
    return _raw_sha256(payload)


def _arg_eval_fingerprint(packet: dict, route: dict) -> str:
    """Fingerprint one argument requirement plus every slide and sentence it cites."""
    slides_by_first = {s["first"]: s for s in packet["slides"]}
    referenced = sorted({route["conclusion_slide"], *route.get("source_slides", {}).values()})
    payload = {
        "route": route,
        "slides": [slides_by_first.get(fid) for fid in referenced],
        "source": [line for line in packet["source"] if line["id"] in set(route.get("source_sentences", []))],
    }
    return _raw_sha256(payload)


def _packet_fingerprints(packet: dict) -> tuple[dict[str, str], dict[str, str]]:
    slide_fps = {
        slide["first"]: _slide_eval_fingerprint(packet, idx)
        for idx, slide in enumerate(packet["slides"])
    }
    arg_fps = {
        f"{route['conclusion_slide']}:{route['id']}": _arg_eval_fingerprint(packet, route)
        for route in packet.get("argument_requirements", [])
    }
    return slide_fps, arg_fps


def _reusable_passed_slides(
    previous_receipt_path: Path | None,
    *,
    model: str,
    criteria: dict[str, str],
) -> tuple[str | None, dict[str, tuple[str, list[dict[str, Any]]]], dict[str, tuple[str, dict[str, Any]]]]:
    """Return (prev_sha, reusable_slides, reusable_args) for unchanged slides/routes that passed."""
    if previous_receipt_path is None or not previous_receipt_path.is_file():
        return None, {}, {}
    try:
        raw_bytes = previous_receipt_path.read_bytes()
        prev_sha = hashlib.sha256(raw_bytes).hexdigest()
        prev = json.loads(raw_bytes)
        prev_run = prev.get("run") or {}
        if prev_run.get("model") != model or prev_run.get("criteria") != criteria:
            return None, {}, {}
        prev_slide_fps = prev_run.get("slide_fingerprints") or {}
        prev_arg_fps = prev_run.get("arg_fingerprints") or {}
        if not isinstance(prev_slide_fps, dict) or not prev_slide_fps:
            return None, {}, {}
        prev_model_checks = _model_checks(prev_run["raw_response"])
        crit_keys = set(criteria)
        by_slide: dict[str, list[dict[str, Any]]] = {}
        by_arg: dict[str, dict[str, Any]] = {}
        for chk in prev_model_checks:
            sid = chk.get("slide")
            crit = chk.get("criterion")
            if not sid or not crit:
                continue
            if crit in crit_keys:
                by_slide.setdefault(sid, []).append(chk)
            else:
                by_arg[f"{sid}:{crit}"] = chk
        reusable_slides: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        for sid, fp in prev_slide_fps.items():
            s_checks = by_slide.get(sid) or []
            if (
                len(s_checks) == len(crit_keys)
                and {c["criterion"] for c in s_checks} == crit_keys
                and all(c.get("passed") is True for c in s_checks)
            ):
                reusable_slides[sid] = (fp, s_checks)
        reusable_args: dict[str, tuple[str, dict[str, Any]]] = {}
        for key, fp in (prev_arg_fps.items() if isinstance(prev_arg_fps, dict) else ()):
            chk = by_arg.get(key)
            if chk is not None and chk.get("passed") is True:
                reusable_args[key] = (fp, chk)
        return prev_sha, reusable_slides, reusable_args
    except (OSError, ValueError, TypeError, KeyError):
        return None, {}, {}


def _build_delta_window(
    packet: dict,
    base_window: dict,
    eval_slides: list[dict],
    eval_args: list[dict],
) -> dict:
    """Build a focused review payload grading only `eval_slides` and `eval_args`, with neighbors as context."""
    eval_firsts = {s["first"] for s in eval_slides}
    all_slides = packet["slides"]
    idx_by_first = {s["first"]: i for i, s in enumerate(all_slides)}
    cited = {first for route in eval_args for first in route.get("source_slides", {}).values()}
    ctx_firsts: set[str] = set(cited)
    for fid in eval_firsts:
        idx = idx_by_first.get(fid)
        if idx is not None:
            if idx > 0:
                ctx_firsts.add(all_slides[idx - 1]["first"])
            if idx + 1 < len(all_slides):
                ctx_firsts.add(all_slides[idx + 1]["first"])
    context_slides = [s for s in all_slides if s["first"] in ctx_firsts and s["first"] not in eval_firsts]
    shown = [*eval_slides, *context_slides]
    needed = {sid for route in eval_args for sid in route.get("source_sentences", [])}
    spans = [(s["first"], s["last"]) for s in shown]
    window_source = [
        line for line in packet["source"]
        if line["id"] in needed or any(a <= line["id"] <= b for a, b in spans)
    ]
    window_sids = {line["id"] for line in window_source}
    cited_sources = {pt.get("source") for s in shown for pt in s.get("points", []) if pt.get("source")}
    window_claims = None
    if isinstance(packet.get("claims"), list):
        window_claims = [
            claim for claim in packet["claims"]
            if claim.get("claim_id") in cited_sources
            or claim.get("stated") in window_sids
            or any(sid in window_sids for p in claim.get("own_passages", []) for sid in p.get("sentences", []))
            or any(
                step.get("evidence_step_id") in cited_sources
                or any(sid in window_sids for a in step.get("anchors", []) for sid in a.get("sentences", []))
                for step in claim.get("evidence_steps", [])
            )
        ]
    window_scripture_texts = _scoped_scripture_texts(packet.get("scripture_texts"), shown)
    return {
        **{key: value for key, value in base_window.items()
           if key not in ("argument_requirements", "source", "slides", "context_slides", "claims", "scripture_texts")},
        **({"claims": window_claims} if window_claims is not None else {}),
        **({"argument_requirements": eval_args} if eval_args else {}),
        **({"scripture_texts": window_scripture_texts} if window_scripture_texts else {}),
        "source": window_source,
        "slides": eval_slides,
        "context_slides": context_slides,
    }


def _partition_window_inheritance(
    window: dict,
    *,
    slide_fps: dict[str, str],
    arg_fps: dict[str, str],
    reusable_slides: dict[str, tuple[str, list[dict[str, Any]]]],
    reusable_args: dict[str, tuple[str, dict[str, Any]]],
) -> tuple[list[dict], list[dict], list[dict], dict[str, str], dict[str, str]]:
    """Split a window into (eval_slides, eval_args, inherited_checks, inherited_slide_fps, inherited_arg_fps)."""
    routes = window.get("argument_requirements") or []
    eval_args: list[dict] = []
    inherited_arg_checks: list[dict] = []
    inherited_arg_fps: dict[str, str] = {}
    for route in routes:
        akey = f"{route['conclusion_slide']}:{route['id']}"
        cur_fp = arg_fps.get(akey)
        prev_entry = reusable_args.get(akey)
        if cur_fp and prev_entry is not None and prev_entry[0] == cur_fp:
            inherited_arg_checks.append(prev_entry[1])
            inherited_arg_fps[akey] = cur_fp
        else:
            eval_args.append(route)
    # Any slide that is the conclusion_slide of a non-inherited argument route must stay in eval_slides.
    forced_eval_firsts = {route["conclusion_slide"] for route in eval_args}
    eval_slides: list[dict] = []
    inherited_slide_checks: list[dict] = []
    inherited_slide_fps: dict[str, str] = {}
    for slide in window["slides"]:
        fid = slide["first"]
        cur_fp = slide_fps.get(fid)
        prev_entry = reusable_slides.get(fid)
        if fid not in forced_eval_firsts and cur_fp and prev_entry is not None and prev_entry[0] == cur_fp:
            inherited_slide_checks.extend(prev_entry[1])
            inherited_slide_fps[fid] = cur_fp
        else:
            eval_slides.append(slide)
    return (
        eval_slides,
        eval_args,
        [*inherited_slide_checks, *inherited_arg_checks],
        inherited_slide_fps,
        inherited_arg_fps,
    )


def run_semantic_eval(slide_path: Path, selection_path: Path, receipt_path: Path, model: str,
                      *, opus_api_spend_root: Path | None = None,
                      previous_receipt_path: Path | None = None,
                      max_workers: int = MAX_EVAL_WORKERS) -> dict:
    """Review the frozen display and write its receipt without editing the candidate."""
    from backend.pipeline.chapter_exposition import chapter_client

    original = slide_path.read_bytes()
    source_bytes = selection_path.read_bytes()
    record = json.loads(original)
    selection = json.loads(source_bytes)
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    if record["decisions_sha256"] != source_sha:
        raise ValueError("Selection does not match this slide candidate")
    if model == record.get("model"):
        raise ValueError(f"Use a different model than the slides ({model})")
    if receipt_path.exists():
        raise ValueError("Semantic Eval receipt already exists")
    subunit = (record.get("claim_context") or {}).get("scope") == "subunit"
    if subunit and chapter_slide_point_timing.PLAN_KEY not in record:
        raise ValueError("Prepare and freeze point timing before semantic Eval")
    if problems := _diagram_timing_problems(record):
        raise ValueError("; ".join(problems))
    packet = semantic_packet(record, selection)
    row = {"type": "object", "additionalProperties": False, "required": ["slide", "criterion", "passed", "evidence"],
           "properties": {"slide": {"type": "string"}, "criterion": {"type": "string", "enum": list(packet["criteria"])},
                          "passed": {"type": "boolean"}, "evidence": {"type": "string"}}}
    requirements = packet.get("argument_requirements", [])
    row["properties"]["criterion"]["enum"].extend(route["id"] for route in requirements)
    if subunit:
        row["properties"]["slide"]["enum"] = [slide["first"] for slide in packet["slides"]]
        row["properties"]["severity"] = {"type": "string", "enum": ["none", "minor", "major"]}
        row["required"] = ["slide", "criterion", "passed", "severity", "evidence"]
    system = SEMANTIC_SYSTEM
    if subunit:
        system += (
            "\n每筆 check 另填 severity：passed=true 填 none；"
            "僅局部措辭精簡、格式小錯且不涉及論證結構或立場變化填 minor；"
            "遺漏核心論據、立場歸屬錯誤、經文或時間錯配、或與論證層衝突填 major。"
        )
    if requirements:
        system += "\n" + ARGUMENT_REVIEW_SYSTEM
    schema = {"type": "object", "additionalProperties": False, "required": ["checks"],
              "properties": {"checks": {"type": "array", "items": row}}}

    def _make_client():
        if opus_api_spend_root is not None:
            from backend.pipeline.claim_anthropic_api import ClaimAnthropicAPI

            return ClaimAnthropicAPI(model=model, max_output_tokens=24000,
                                     spend_root=opus_api_spend_root.resolve())
        return chapter_client(model)

    slide_fps, arg_fps = _packet_fingerprints(packet) if subunit else ({}, {})
    prev_slide_sha, reusable_slides, reusable_args = (
        _reusable_passed_slides(previous_receipt_path, model=model, criteria=packet["criteria"])
        if subunit else (None, {}, {})
    )
    windows = review_windows(packet) if subunit else []
    inherited_windows: dict[str, dict[str, str]] = {}
    inherited_slides_meta: dict[str, dict[str, str]] = {}
    inherited_args_meta: dict[str, dict[str, str]] = {}
    client_backend: str | None = None

    def _invoke_window(number: int, payload: dict, eval_args: list[dict], *, use_window_note: bool = True) -> tuple[dict, Any]:
        nonlocal client_backend
        from backend.pipeline.chapter_slide_claims import RecordedClient, digest

        task_client = _make_client()
        if opus_api_spend_root is not None:
            client_backend = task_client.backend
        w_row = json.loads(json.dumps(row))
        w_row["properties"]["slide"]["enum"] = [slide["first"] for slide in payload["slides"]]
        w_row["properties"]["criterion"]["enum"] = [
            *packet["criteria"], *(route["id"] for route in eval_args)]
        w_schema = {"type": "object", "additionalProperties": False, "required": ["checks"],
                    "properties": {"checks": {"type": "array", "items": w_row}}}
        w_system = (SEMANTIC_SYSTEM + ("\n" + ARGUMENT_REVIEW_SYSTEM if eval_args else "")
                    + ("\n" + WINDOW_NOTE if use_window_note else ""))
        w_prompt = json.dumps(payload, ensure_ascii=False)
        if opus_api_spend_root is not None:
            request = {"model": model, "system": w_system, "user": w_prompt, "schema": w_schema}
            task_client.call_artifacts = receipt_path.with_suffix(".reviewer-api") / digest(request) / "transport"
            answer = task_client.generate_json(w_system, w_prompt, w_schema)
        else:
            record_dir = (
                receipt_path.with_suffix(".reviewer") / f"window-{number}"
                if windows else receipt_path.with_suffix(".reviewer")
            )
            answer = RecordedClient(task_client, record_dir, once=True).generate_json(w_system, w_prompt, w_schema)
        return answer, getattr(task_client, "last_raw_response", None) or answer

    if windows:
        # A long unit is reviewed window by window: each call judges only its own slides.
        prev_sha, reusable = _reusable_passed_windows(
            previous_receipt_path, model=model, criteria=packet["criteria"]
        )
        answers: list[dict | None] = [None] * len(windows)
        raws: list[Any] = [None] * len(windows)
        pending_tasks: list[tuple[int, dict, list[dict], list[dict]]] = []
        for number, window in enumerate(windows, 1):
            w_sha = _raw_sha256(window)
            window_expected = (
                {(slide["first"], key) for slide in window["slides"] for key in packet["criteria"]}
                | {(route["conclusion_slide"], route["id"]) for route in window.get("argument_requirements", [])}
            )
            if w_sha in reusable:
                prev_raw, prev_checks = reusable[w_sha]
                if not _receipt_checks(prev_checks, window_expected):
                    answers[number - 1] = {"checks": prev_checks}
                    raws[number - 1] = prev_raw
                    inherited_windows[str(number)] = {
                        "from_receipt_sha256": prev_sha or "",
                        "window_packet_sha256": w_sha,
                    }
                    continue
            eval_slides, eval_args, inh_checks, inh_sfps, inh_afps = _partition_window_inheritance(
                window,
                slide_fps=slide_fps,
                arg_fps=arg_fps,
                reusable_slides=reusable_slides,
                reusable_args=reusable_args,
            )
            for fid, fp in inh_sfps.items():
                inherited_slides_meta[fid] = {"from_receipt_sha256": prev_slide_sha or "", "slide_fp": fp}
            for akey, fp in inh_afps.items():
                inherited_args_meta[akey] = {"from_receipt_sha256": prev_slide_sha or "", "arg_fp": fp}
            if not eval_slides and not eval_args:
                answers[number - 1] = {"checks": inh_checks}
                raws[number - 1] = {"inherited_checks": inh_checks, "delta_response": None}
                continue
            if inh_checks:
                delta_payload = _build_delta_window(packet, window, eval_slides, eval_args)
                pending_tasks.append((number, delta_payload, eval_args, inh_checks))
            else:
                pending_tasks.append((number, window, window.get("argument_requirements") or [], []))

        def _run_task(task: tuple[int, dict, list[dict], list[dict]]) -> tuple[int, dict, Any]:
            num, payload, e_args, inh_checks = task
            ans, r = _invoke_window(num, payload, e_args, use_window_note=True)
            if inh_checks:
                return num, {"checks": [*inh_checks, *ans["checks"]]}, {"inherited_checks": inh_checks, "delta_response": r}
            return num, ans, r

        if len(pending_tasks) > 1 and max_workers > 1:
            with ThreadPoolExecutor(max_workers=min(max_workers, len(pending_tasks))) as pool:
                for num, ans, r in pool.map(_run_task, pending_tasks):
                    answers[num - 1] = ans
                    raws[num - 1] = r
        else:
            for task in pending_tasks:
                num, ans, r = _run_task(task)
                answers[num - 1] = ans
                raws[num - 1] = r

        raw = {"windows": raws}
        checks = [check for answer in answers for check in answer["checks"]]
    else:
        eval_slides, eval_args, inh_checks, inh_sfps, inh_afps = (
            _partition_window_inheritance(
                packet,
                slide_fps=slide_fps,
                arg_fps=arg_fps,
                reusable_slides=reusable_slides,
                reusable_args=reusable_args,
            )
            if subunit and (reusable_slides or reusable_args)
            else (packet["slides"], requirements, [], {}, {})
        )
        for fid, fp in inh_sfps.items():
            inherited_slides_meta[fid] = {"from_receipt_sha256": prev_slide_sha or "", "slide_fp": fp}
        for akey, fp in inh_afps.items():
            inherited_args_meta[akey] = {"from_receipt_sha256": prev_slide_sha or "", "arg_fp": fp}
        if subunit and inh_checks and not eval_slides and not eval_args:
            raw = {"inherited_checks": inh_checks, "delta_response": None}
            checks = inh_checks
        elif subunit and inh_checks:
            delta_payload = _build_delta_window(packet, packet, eval_slides, eval_args)
            ans, delta_raw = _invoke_window(1, delta_payload, eval_args, use_window_note=True)
            raw = {"inherited_checks": inh_checks, "delta_response": delta_raw}
            checks = [*inh_checks, *ans["checks"]]
        else:
            client = _make_client()
            if opus_api_spend_root is not None:
                client_backend = client.backend
            prompt = json.dumps(packet, ensure_ascii=False)
            if opus_api_spend_root is not None:
                from backend.pipeline.chapter_slide_claims import digest

                request = {"model": model, "system": system, "user": prompt, "schema": schema}
                client.call_artifacts = receipt_path.with_suffix(".reviewer-api") / digest(request) / "transport"
                answer = client.generate_json(system, prompt, schema)
            elif subunit:
                # Reuse the exact recorded review when receipt writing was interrupted.
                from backend.pipeline.chapter_slide_claims import RecordedClient

                answer = RecordedClient(client, receipt_path.with_suffix(".reviewer"), once=True).generate_json(
                    system, prompt, schema)
            else:
                answer = client.generate_json(system, prompt, schema)
            raw = getattr(client, "last_raw_response", None) or answer
            checks = answer["checks"]
    timing = {}
    if subunit:
        if any(check["criterion"] == "timing" for check in checks):
            raise ValueError("Subunit point timing decisions must come from frozen timing evidence")
        plan = record[chapter_slide_point_timing.PLAN_KEY]
        timing = {"point_timing": plan}
        checks = _assemble_checks(record["slides"], checks, plan)
    if slide_path.read_bytes() != original or selection_path.read_bytes() != source_bytes:
        raise ValueError("Slides or source changed during semantic Eval")
    receipt = with_run({"schema_version": SEMANTIC_SCHEMA_VERSION, "slides_sha256": _semantic_record_sha256(record),
                        "selection_sha256": source_sha, "checks": checks, **timing}, model, raw)
    if subunit:
        receipt["run"]["packet_sha256"] = _raw_sha256(packet)
        receipt["run"]["criteria"] = packet["criteria"]
        receipt["run"]["slide_fingerprints"] = slide_fps
        if arg_fps:
            receipt["run"]["arg_fingerprints"] = arg_fps
        if windows:
            receipt["run"]["window_packets"] = [_raw_sha256(window) for window in windows]
            if inherited_windows:
                receipt["run"]["inherited_windows"] = inherited_windows
        if inherited_slides_meta:
            receipt["run"]["inherited_slides"] = inherited_slides_meta
        if inherited_args_meta:
            receipt["run"]["inherited_args"] = inherited_args_meta
    if opus_api_spend_root is not None:
        receipt["run"].update(backend=client_backend or "anthropic_api", usage=raw.get("usage") if isinstance(raw, dict) else None)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=receipt_path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_text(json.dumps(receipt, ensure_ascii=False, indent=1))
        receipt_path.hardlink_to(temp)
    finally:
        temp.unlink()
    return receipt


def main():
    import argparse
    from backend.pipeline.chapter_exposition import file_sha256

    parser = argparse.ArgumentParser(description="Export the exact slide candidate and its semantic Eval criteria")
    parser.add_argument("slides", type=Path)
    parser.add_argument("selection", type=Path)
    parser.add_argument("--verify", type=Path, help="Verify a saved semantic Eval without issuing a model call")
    parser.add_argument("--run", type=Path, help="Call the evaluator model and write the semantic Eval here")
    parser.add_argument("--model", default="claude-opus-5-5", help="Evaluator; must differ from the slide model")
    parser.add_argument("--opus-api-spend-root", type=Path, help="Use the billed Opus API and save its usage here")
    args = parser.parse_args()
    if args.opus_api_spend_root and not args.run:
        parser.error("--opus-api-spend-root requires --run")
    if args.opus_api_spend_root:
        from dotenv import load_dotenv

        load_dotenv()
    if args.run:
        receipt = run_semantic_eval(args.slides, args.selection, args.run, args.model,
                                    opus_api_spend_root=args.opus_api_spend_root)
        problems = semantic_eval_problems(args.slides, args.selection, args.run)
        print(json.dumps({"status": "failed" if problems else "passed", "problems": problems,
                          "checks": len(receipt["checks"])}, ensure_ascii=False))
        return int(bool(problems))
    if args.verify:
        problems = semantic_eval_problems(args.slides, args.selection, args.verify)
        print(json.dumps({"status": "failed" if problems else "passed", "problems": problems}, ensure_ascii=False))
        return int(bool(problems))
    record = json.loads(args.slides.read_text())
    if record["decisions_sha256"] != file_sha256(args.selection):
        parser.error("Selection does not match this slide candidate")
    fields = {"schema_version": SEMANTIC_SCHEMA_VERSION, "slides_sha256": semantic_slide_sha256(args.slides),
              "selection_sha256": file_sha256(args.selection)}
    print(json.dumps({**semantic_packet(record, json.loads(args.selection.read_text())),
                      "receipt_fields": fields,
                      "receipt_check_fields": ["slide", "criterion", "passed", "evidence"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
