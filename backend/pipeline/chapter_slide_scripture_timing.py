"""Locate Scripture readings after the sub-unit writer has selected references."""

import re

from backend.api.scripture import (
    _BARE_VERSE_PATTERN, CHINESE_BOOKS, chinese_number, parse_reference, slide_reference_slugs, spoken_references,
)
from backend.pipeline.chapter_slide_eval import Bible, _bigrams, reads_scripture
from backend.pipeline.chapter_slides import scripture_covers

_SPOKEN_FILLER = re.compile(r"[啊呀呢][，,]\s*(?=第?[一二三四五六七八九十百零兩两0-9]+章)")
_QUOTED_WORDS = re.compile(r"[「『]([^」』]+)[」』]?")


def _related(left, right):
    a, b = parse_reference(left), parse_reference(right)
    return scripture_covers(a, b) or scripture_covers(b, a)


def _same_chapter(left, right):
    """He reads 13:13–15 in a row: the sentence that starts 13:13 may also start 13:15 (U15 lecture 3)."""
    a, b = parse_reference(left), parse_reference(right)
    return bool(a and b and (a["slug"], a["chapter"]) == (b["slug"], b["chapter"]))


def bare_verse_slugs(text: str, known) -> set[str]:
    """「二十三節」 said alone, in a slide whose cited verses all sit in one chapter, is that chapter's verse.

    U15 lecture 2: 「二十三節……『有耳可聽的，就應當聽！』」 was placed as Mark 4:9, whose words
    differ only by 「耶穌又說」, because a sentence on its own names no book or chapter."""
    chapters = set()
    for slug in known:
        ref = parse_reference(slug)
        if not ref:
            return set()
        chapters.add((ref["slug"], ref["chapter"]))
    if len(chapters) != 1:
        return set()
    ((book, chapter),) = chapters
    found = set()
    for match in _BARE_VERSE_PATTERN.finditer(text or ""):
        if (verse := chinese_number(match.group("verse"))):
            found.add(f"{book}-{chapter}-{verse}")
    return found


_BARE_CHAPTER_VERSE_PATTERN = re.compile(
    r"第?(?P<chapter>[一二三四五六七八九十百零兩两0-9]+)章\s*第?(?P<verse>[一二三四五六七八九十百零兩两0-9]+)節"
)


def bare_chapter_verse_slugs(text: str, known) -> set[str]:
    """「第12章第一節」 said without a book name, when all cited verses on the slide belong
    to one book (e.g. 1 Cor (3) U06 S0008 citing 1co-7-1, 1co-8-1, 1co-12-1)."""
    books = set()
    for slug in known:
        ref = parse_reference(slug)
        if not ref:
            return set()
        books.add(ref["slug"])
    if len(books) != 1:
        return set()
    (book,) = books
    found = set()
    for match in _BARE_CHAPTER_VERSE_PATTERN.finditer(text or ""):
        ch = chinese_number(match.group("chapter"))
        vs = chinese_number(match.group("verse"))
        if ch and vs:
            found.add(f"{book}-{ch}-{vs}")
    return found


_BOOK_NAMES = dict(CHINESE_BOOKS)
_COMPACT_CITATION = re.compile(r"([一-龥]{1,6})\s*(\d+[:：]\d+(?:\s*[-–—]\s*\d+)?)")


def _compact_citation_slugs(text: str) -> list[str]:
    """Extract compact written citations embedded in Chinese prose (e.g. 「在羅8:12-13命令」)."""
    from backend.api.scripture import reference_slugs

    found: list[str] = []
    for match in _COMPACT_CITATION.finditer(text or ""):
        prefix, nums = match.group(1), match.group(2).replace("：", ":").replace("–", "-").replace("—", "-")
        for i in range(len(prefix)):
            slugs = reference_slugs(f"{prefix[i:]}{nums}")
            if slugs:
                found.extend(slugs)
                break
    return found


def bare_book_slugs(text: str, known) -> set[str]:
    """A full Chinese book name spoken without a chapter number (e.g. 「你看民數記一樣，耶和華不輕易發怒…」)
    disambiguates parallel passages from different books cited on the same slide (Romans 4 U07 S0761)."""
    if not text:
        return set()
    found = set()
    for slug in known:
        ref = parse_reference(slug)
        if not ref:
            continue
        name = _BOOK_NAMES.get(ref["slug"])
        if name and name in text:
            found.add(slug)
    return found


def _piecemeal_start(slug, source, verse_text, explicit_verse_refs, matches):
    """Fallback when JEV returns no single-sentence 'start' (e.g. clause-by-clause exposition).

    Anchors at/after an explicit citation of `slug` if present, trims leading sentences whose
    matched bigrams are strictly contained in (or 2-bigram noise before) a stronger later hit,
    and checks true verse-bigram coverage ratio instead of raw count.
    """
    verse_bigrams = _bigrams(verse_text)
    if not verse_bigrams:
        return None
    target_ref = parse_reference(slug)
    cited_sids = [
        sid for sid in source
        if slug in explicit_verse_refs[sid]
        or (target_ref is not None and any(
            (eref := parse_reference(ref)) is not None and scripture_covers(eref, target_ref)
            for ref in explicit_verse_refs[sid]
        ))
    ]
    min_sid = cited_sids[0] if cited_sids else None
    matching_sids = [
        sid for sid, txt in source.items()
        if (min_sid is None or sid >= min_sid)
        and (not matches[sid] or slug in matches[sid] or slug in explicit_verse_refs[sid])
        and len(_bigrams(txt) & verse_bigrams) >= 2
    ]
    while len(matching_sids) >= 2:
        first_hit = _bigrams(source[matching_sids[0]]) & verse_bigrams
        if any(
            first_hit < (later_hit := _bigrams(source[later]) & verse_bigrams)
            or (len(first_hit) <= 2 and len(later_hit) >= 8)
            for later in matching_sids[1:]
        ):
            matching_sids.pop(0)
        else:
            break
    if not matching_sids:
        return None
    combined_hits = set().union(*(_bigrams(source[sid]) for sid in matching_sids)) & verse_bigrams
    coverage = len(combined_hits) / len(verse_bigrams)
    if min_sid is not None and coverage >= 0.20:
        return matching_sids[0]
    if len(matching_sids) >= 2 and coverage >= 0.20 and len(combined_hits) >= 6:
        return matching_sids[0]
    if len(matching_sids) == 1:
        single_hit = _bigrams(source[matching_sids[0]]) & verse_bigrams
        if len(single_hit) >= 8 or len(single_hit) / len(verse_bigrams) >= 0.50:
            return matching_sids[0]
    return None


def _readings_for_slide(slide, source, wanted, confirmed, bible, ask, unplaced=None, *, writer_min_anchor=None):
    known = wanted | {slug for _, slug in confirmed}
    placements = set(confirmed)
    found = {slug for _, slug in confirmed}
    min_anchor = writer_min_anchor or {}
    texts = {slug: _scripture_text(slug, bible) for slug in known}
    matches = {}
    explicit = {}
    explicit_verse_refs = {}
    previous = set()
    active = set()
    for sid, text in source.items():
        said = [slug for _, slug in spoken_references(_SPOKEN_FILLER.sub("", text))]
        said += _compact_citation_slugs(text)
        said += sorted(bare_chapter_verse_slugs(text, known))
        known_bare = sorted(bare_verse_slugs(text, known))
        said += known_bare
        explicit_refs = {slug for slug in known if any(_related(slug, ref) for ref in said)}
        said_books = {ref["slug_book"] for item in said if (ref := parse_reference(item)) is not None}
        bare_books = {slug for slug in bare_book_slugs(text, known)
                      if (ref := parse_reference(slug)) is not None and ref["slug_book"] not in said_books}
        explicit_verse_refs[sid] = explicit_refs
        explicit[sid] = explicit_refs | bare_books
        quoted = _QUOTED_WORDS.findall(text)
        matches[sid] = {
            slug for slug in known
            if sid >= min_anchor.get(slug, "")
            and (reads_scripture(text, slug, bible)
                 or any(reads_scripture(quote, slug, bible) for quote in quoted))
        }
        if explicit[sid]:
            matches[sid] &= explicit[sid]
            active = set(explicit[sid])
        elif len(matches[sid]) > 1:
            # Bare verse numbers from the active chapter only disambiguate competing matches;
            # they never block or erase a single verbatim reading from another chapter.
            active_bare = bare_verse_slugs(text, active) if not known_bare else set()
            active_bare_refs = {slug for slug in known if any(_related(slug, ref) for ref in active_bare)}
            if matches[sid] & active_bare_refs:
                matches[sid] &= active_bare_refs
        if not explicit[sid] and matches[sid]:
            # When the professor is already reading a passage and quotes a short clause
            # shared by a parallel Gospel (e.g. Luke 20:10 vs Mark 12:3), keep the active
            # passage instead of flipping to a shorter parallel verse.
            best_overlap = max(_overlap(text, texts[m]) for m in matches[sid])
            if active and (continuing := {a for a in active
                                          if (a in matches[sid] and _overlap(text, texts[a]) >= best_overlap - 0.05)
                                          or (_spoken_coverage(text, texts[a]) >= 0.75
                                              and _overlap(text, texts[a]) >= best_overlap)}):
                matches[sid] = continuing
            if len(matches[sid]) > 1:
                scores = {slug: _overlap(text, texts[slug]) for slug in matches[sid]}
                best = {slug for slug, score in scores.items() if score == max(scores.values())}
                matches[sid] = best if len(best) == 1 else set()
        if matches[sid]:
            active = set(matches[sid])
        for slug in matches[sid] - previous:
            placements.add((sid, slug))
            found.add(slug)
        previous = matches[sid]

    resolved = [parse_reference(slug) for slug in found]
    pending = {slug for slug in wanted if not any(
        scripture_covers(ref, parse_reference(slug)) for ref in resolved)}
    # Never let heuristic guesses block JEV from seeing a candidate sentence: ask JEV
    # across the whole slide for every unresolved verse, using explicit refs only to break ties.
    questions = {
        f"{slug}:{sid}": {"type": "choice",
            "instructions": f"只看本張上下文。{sid} 是否是這一次開始讀出或近乎逐字引述 {slug} 的位置？"
                            "用經文原句辨別相似的平行經文。直接引述一節的部分也算，"
                            "包括為解釋或糾正譯法而先念出該節可辨認的詞句；"
                            "若講員口誤報錯章節號但實際引述的是該節原句，仍以實際引述內容判定為 start。"
                            "若跨句引用，可以讀相鄰句。只報章節、一般轉述、繼續同一處或誦讀另一節均不算開始。",
            "criteria": {"start": "開始讀這一處經文", "other": "沒有開始讀這一處", "uncertain": "不能確定"}}
        for slug in sorted(pending) for sid in source
    }
    answers = {}
    if questions:
        from backend.pipeline.chapter_slide_point_timing import _ask_batches
        from backend.pipeline.claim_flash_common import JEV_BYTES
        from backend.pipeline.evidence_refresh import MODEL

        state = {"原文": source, "候選經文": {slug: texts[slug] for slug in sorted(pending)}}
        answers = _ask_batches(state, questions, ask, MODEL, JEV_BYTES)
    problems = []
    for slug in sorted(pending):
        candidates = [sid for sid in source if answers.get(f"{slug}:{sid}") == "start"]
        if not candidates:
            fallback_sid = _piecemeal_start(slug, source, texts[slug], explicit_verse_refs, matches)
            if fallback_sid is not None:
                placements.add((fallback_sid, slug))
                continue
            # A cited passage he never reads (U02: 「教訓人又醫治百姓諸般的病症」 borrows 4:23's
            # words to sum up 8–9) is not shown. With `unplaced`, report it instead of
            # rejecting the slides; the eval still checks every reading he does make is shown.
            if unplaced is None:
                problems.append(f"{slide['title']}：無法定位 {slug} 的實際朗讀")
            else:
                unplaced.append(f"{slide['title']}：{slug} 沒有定位到朗讀，未顯示")
            continue
        # One candidate is enough to place the first reading. Playback's
        # existing re-read detection handles repeats of that verse.
        sid = max(candidates, key=lambda item: (slug in explicit[item], _overlap(source[item], texts[slug])))
        placements.add((sid, slug))
    return placements, problems


def locate_readings(raw, lines, verified, ask, *, bible=None, unplaced=None):
    """Keep recorded readings and find distinct occurrences inside each slide."""
    bible = bible or Bible()
    positions = {line["id"]: i for i, line in enumerate(lines)}
    starts = [slide.get("first") for slide in raw]
    if any(sid not in positions for sid in starts) or starts != sorted(set(starts)):
        return [], ["Invalid slide boundaries for Scripture timing"]
    placements = {(item["sentence"], item["slug"]) for item in verified}
    problems = []
    for i, slide in enumerate(raw):
        first = positions[starts[i]]
        last = positions[starts[i+1]] if i+1 < len(starts) else len(lines)
        source = {line["id"]: line["text"] for line in lines[first:last]}
        wanted = set()
        writer_anchored = set()
        for item in slide.get("scriptures", []):
            refs = slide_reference_slugs(item.get("ref", ""))
            if not refs:
                problems.append(f"{slide['title']}：經文出處讀不出來（{item.get('ref')}）")
                continue
            explicit_sid = item.get("sentence")
            if isinstance(explicit_sid, str) and explicit_sid in source:
                for slug in refs:
                    writer_anchored.add((explicit_sid, slug))
            else:
                wanted.update(refs)
        confirmed = {(sid, slug) for sid, slug in placements if sid in source} | writer_anchored
        writer_min_anchor: dict[str, str] = {}
        for sid, slug in writer_anchored:
            if slug not in writer_min_anchor or sid < writer_min_anchor[slug]:
                writer_min_anchor[slug] = sid
        readings, unresolved = _readings_for_slide(
            slide, source, wanted, confirmed, bible, ask, unplaced, writer_min_anchor=writer_min_anchor
        )
        placements.update(readings)
        problems.extend(unresolved)
    return [{"sentence": sid, "slug": slug} for sid, slug in sorted(placements)], problems


def _overlap(text, verse):
    verse_pairs = _bigrams(verse)
    quotes = _QUOTED_WORDS.findall(text)
    return max(len(_bigrams(part) & verse_pairs) for part in (text, *quotes))


def _spoken_coverage(text: str, verse: str) -> float:
    pairs = _bigrams(text)
    if len(pairs) < 4:
        return 0.0
    return len(pairs & _bigrams(verse)) / len(pairs)


def _scripture_text(slug, bible):
    ref = parse_reference(slug)
    chapter = bible.chapter(ref["slug_book"], ref["chapter"])
    return " ".join(chapter.get(str(n), "") for n in range(ref["start"], ref["end"] + 1))
