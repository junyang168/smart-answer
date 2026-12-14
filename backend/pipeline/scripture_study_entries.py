"""Compile a study passage from an applied argument unit and the chapter listening index.

Replay a saved selection against current sources:
  python -m backend.pipeline.scripture_study_entries selection.json chapter-audio.json output.json

With --generate CALL_DIRECTORY the same command takes a unit scope, records a
blind candidate request, and compiles its answer. Generation output belongs in
a trial directory until its semantic selection has been evaluated.
"""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, Field

from backend.bible_study.cuv import chapter
from backend.pipeline.series_unit_reader import _read_unit_from_db


class StudyEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    intro: str
    verses: list[int] = Field(min_length=2, max_length=2)
    positions: list[int] = Field(min_length=2, max_length=2)
    nodes: list[str] = Field(min_length=1)
    section: str
    extension_of: str


class Candidates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[StudyEntry]


def slide_outline(slide):
    """Project the synchronized deck in teaching order; diagram assets retain attribution."""
    outline = {key: slide[key] for key in ("at", "seconds", "title", "verses", "scriptures",
                                           "inline_notes") if key in slide}
    outline["points"] = [{key: point[key] for key in ("at", "text") if key in point}
                         for point in slide.get("points", [])]
    if slide.get("diagram"):
        diagram = slide["diagram"]
        outline["diagram"] = {k: diagram[k] for k in ("at", "title", "origin", "kind", "sha256")
                              if k in diagram}
    return outline


def timed_deck(recording):
    slides = recording.get("slides") or []
    for index, slide in enumerate(slides):
        page = slide_outline(slide)
        if "seconds" not in page:
            next_at = (slides[index + 1]["at"] if index + 1 < len(slides)
                       else max(clip["end"] for clip in recording["stretches"]))
            page["seconds"] = max(0, next_at - page["at"])
        yield page


def listening_outline(graph, audio, target):
    """Keep parent and sibling order. Attach page evidence to runs overlapping the unit."""
    positions = defaultdict(list)
    for position, sentence in enumerate(graph["sentences"], 1):
        positions[sentence["source_id"], sentence["text"]].append(position)
    counts = Counter((r["transcript_id"], line["text"]) for section in audio["sections"]
                     for r in section["sermons"] for line in r["transcript"])
    parents = set()
    run_anchors = {}
    for section in audio["sections"]:
        parent = section.get("unit_passage", section["passage"])
        if parent == target:
            parents.add(parent)
        for recording in section["sermons"]:
            anchors = []
            for line in recording["transcript"]:
                key = recording["transcript_id"], line["text"]
                if counts[key] == 1 and len(positions.get(key, ())) == 1:
                    anchors.append((line["at"], positions[key][0]))
            if anchors:
                parents.add(parent)
                run_anchors[section["passage"], recording["source_id"]] = anchors
    outline = []
    for section in audio["sections"]:
        parent = section.get("unit_passage", section["passage"])
        if parent not in parents:
            continue
        run = {k: section[k] for k in ("unit_id", "unit_passage", "unit_label", "sub_unit_id",
                                      "label", "continued", "passage") if k in section}
        run["recordings"] = []
        for recording in section["sermons"]:
            if not recording.get("media_url"):
                continue
            anchors = run_anchors.get((section["passage"], recording["source_id"]), [])
            detail = {"source": recording["transcript_id"], "recording": recording["source_id"],
                      "stretches": recording["stretches"], "slides": []}
            for page in timed_deck(recording):
                page_end = page["at"] + page["seconds"]
                page["matched_positions"] = [pos for t, pos in anchors if page["at"] <= t < page_end]
                detail["slides"].append(page)
            run["recordings"].append(detail)
        outline.append(run)
    return outline


def reading_matches(sentences, target):
    """Only unique whole-verse matches are hints. Keep original text for judgement."""
    def key(text):
        return re.sub(r'[^a-zA-Z0-9一-鿿]', '', text).replace('着', '著').replace('裏', '裡')

    lookup = defaultdict(list)
    for verse, text in target.items():
        if key(text):
            lookup[key(text)].append(int(verse))
    return [{"position": i, "verse": matches[0]}
            for i, sentence in enumerate(sentences, 1)
            if len(matches := lookup.get(key(sentence["text"]), [])) == 1]


def omitted_markers(graph, audio):
    """Identify sentence positions and nodes that fall outside playable (non-left_out) stretches."""
    sentences = graph["sentences"]
    recordings_by_source = defaultdict(list)
    for section in audio["sections"]:
        for recording in section["sermons"]:
            if recording.get("media_url"):
                recordings_by_source[recording["transcript_id"]].append(recording)
    omitted_positions = set()
    for pos, sentence in enumerate(sentences, 1):
        recs = recordings_by_source.get(sentence["source_id"], [])
        if len(recs) != 1:
            continue
        recording = recs[0]
        audible_stretches = [(c["start"], c["end"]) for c in recording["stretches"] if not c.get("left_out")]
        try:
            line = boundary(sentences, pos, recording["transcript"], edge="inside")
        except ValueError:
            omitted_positions.add(pos)
            continue
        if not any(lo <= line["at"] <= line["end"] <= hi for lo, hi in audible_stretches):
            omitted_positions.add(pos)
    omitted_nodes = sorted(
        nid for nid, node in graph["nodes"].items()
        if node.get("at") and all(p in omitted_positions for p in node["at"])
    )
    return sorted(omitted_positions), omitted_nodes


def _chapter_zh(chapter: int) -> str:
    digits = "零一二三四五六七八九"
    if chapter <= 0:
        return str(chapter)
    if chapter < 10:
        return digits[chapter]
    if chapter == 10:
        return "十"
    if chapter < 20:
        return f"十{digits[chapter % 10]}"
    tens, ones = divmod(chapter, 10)
    return f"{digits[tens]}十{digits[ones] if ones else ''}"


def _has_target_chapter_mention(sentences, spec) -> bool:
    chapter = int(spec["chapter"])
    zh = _chapter_zh(chapter)
    pattern = re.compile(rf"(?:第\s*{chapter}\s*章|{chapter}\s*章|第?\s*{zh}\s*章|(?<!\d){chapter}\s*[:：]\s*\d)")
    return any(pattern.search(s.get("text") or "") for s in sentences)


def study_packet(spec, graph, audio, verses, *, previous_unit=None):
    passage = f"{spec['book'].lower()}-{spec['chapter']}-{spec['first_verse']}-{spec['last_verse']}"
    sections = listening_outline(graph, audio, passage)
    target = {str(v): verses[str(v)] for v in range(spec["first_verse"], spec["last_verse"] + 1)}
    packet = {
        "target": target, "reading_matches": reading_matches(graph["sentences"], target),
        "unit_revision": graph["change_set_id"], "listening_version": audio["resume_version"],
        "sections": sections, "nodes": graph["nodes"], "edges": graph["edges"],
        "question_states": graph.get("question_states", []),
        "sentences": [{"position": i, "source": s["source_id"], "time": s.get("time"), "text": s["text"]}
                      for i, s in enumerate(graph["sentences"], 1)],
    }
    if previous_unit:
        packet["previous_unit"] = previous_unit
    if not packet["reading_matches"]:
        packet["slide_verses_are_unit_hints"] = True
        if not _has_target_chapter_mention(graph["sentences"], spec):
            packet["no_target_chapter_mentions"] = True
    omitted_positions, omitted_nodes = omitted_markers(graph, audio)
    if omitted_positions:
        packet["omitted_positions"] = omitted_positions
    if omitted_nodes:
        packet["omitted_nodes"] = omitted_nodes
    return packet


EXTRACT_PROMPT = (
    "你負責從講道口述與論證結構中，篩選對應目標經文（target）的查經入口。請嚴格遵守以下五項正交原則：\n"
    "一、收錄邊界（何時收錄、何時回空陣列）\n"
    "- 只收錄實際展開目標經文的獨立釋經講解，或由目標章經文直接引出、藉他卷持續論證（含反例辯析）並最終回扣目標章主旨的完整神學專題展開（可作主入口延續或 extension_of）。\n"
    "- 以下情況不另設入口；若全段皆屬此類，必須回傳空陣列 []：純例證或牧養勸勉；主講他章時僅花數十秒至一分鐘順帶旁引目標章某節（如與多處平行經文並列佐證，或預告「日後／數週後再詳講」）；承接他章而展開的跨卷附論或他章問答旁支；單獨起聽欠缺前提語境的碎片。\n"
    "- 錄音檔名、章號、投影片與單元標題僅供定位，絕不可憑檔名數字（如「羅馬書11章7揀選」）或投影片標註硬掛未講解的經節。若輸入標註 no_target_chapter_mentions 為 true 且 reading_matches 為空，尤須核對口述是否確係緊接同章 previous_unit 展開目標章核心神學專題，否則必須回空陣列。\n"
    "二、經節範圍（verses）\n"
    "- verses 只填該入口實際展開講解的目標章起訖節，選定前須逐節對照 target 和合本經文（reading_matches 僅作提示，未匹配不代表沒讀，有匹配也不代表必有獨立講解）。\n"
    "- 若明示連續通讀並作為同一事件主解，verses 填完整讀段首末節（含收束節）；若開頭先通讀大段再分題細講，各子入口只填各自實際講解的經節（惟開頭若有完整篇幅的總體結構或大綱釋經，應另立涵蓋全段的總覽入口）。\n"
    "- 讀經但明示延後、或僅因簡短回顧前文／提及背景前提／跳躍旁引而帶過的經節，不得拉進 verses；絕不可把 verses 拉成跨越中間未講解經節的寬區間。延伸題（extension_of）未進入新經文時保留在父題對應經節。\n"
    "三、段落完整性與邊界（positions）\n"
    "- 每個入口的 positions 首末句必須全部落在同一個錄音 source 內，嚴禁跨 source，亦不可選取 omitted_positions / omitted_nodes（已剪除片段）。\n"
    "- 起點 positions[0] 須具備完整起聽語境（涵蓋開頭點題與引出提問的鋪墊句、核心論證前提及首張引用投影片的起句），不可只截結論或從連續論點半途（如「第四個困難」）腰斬起聽；終點 positions[1] 須包含完整論證與回扣收束（含例證後的總結），不可把同一組連續論證與其總結拆成無頭無尾的兩半。\n"
    "- 不得將入口內或首尾長達數分鐘、與釋經無關的個人生平、閒談、見證或他章旁論併入 positions：若前後各有可獨立起聽的釋經段落，應拆為前後入口並濾除中間離題段；結尾僅短暫宣讀總結投影片重述前段結論的叮囑語，不另設入口。\n"
    "四、多堂續講與複習\n"
    "- 同一主題橫跨多堂錄音（不同 source）時，續講那堂若有實質新展開（或前堂先以他卷建立核心神學前提、後堂回扣目標經文），各堂須各自立題，不可因「不重列同題」而遺漏；續講開頭若首次正面回答前堂未交代的核心釋經問題（即使後段簡要重提），亦須保留。\n"
    "- 若新堂僅簡短前情回顧、重用舊投影片重述同套論證而未展開新釋經，或前堂僅簡短起頭約一分鐘而後堂從頭完整重講者，不重複立題；但若講者口頭謙稱「複習上週」卻以完整數分鐘深入定義核心神學詞彙並供後續入口沿用，屬實質釋經，不可遺漏。\n"
    "五、節點、標題與導讀忠實度\n"
    "- 同一講解只輸出一次，每個入口 id 唯一，不在主入口範圍內重疊切出碎片；延伸題列於父題之後並以 extension_of 指向父題 id，其餘填空字串；section 使用對應播放段的 passage。\n"
    "- nodes 列出的每個節點，其 at 須至少有一句落在該入口自身 positions[0]..positions[1] 閉區間內（且非 left_out）；延伸題不可引用只在父題範圍內的節點。\n"
    "- title（繁體中文短題）與 intro（一句緊扣起聽與收束重點的聆聽線索）須嚴格貼合該段實際口述與講者用語，嚴禁超出原話、引入未提及概念，或把留待後段才展開的內容寫成主標題。"
)


def extract_entries(spec, graph, audio, verses, client, *, feedback=None, previous_unit=None):
    """Generate a blind candidate, or a bounded revision when review feedback is supplied."""
    from backend.pipeline.chapter_slide_claims import digest

    packet = study_packet(spec, graph, audio, verses, previous_unit=previous_unit)
    if feedback is None:
        prompt, payload = EXTRACT_PROMPT, packet
    else:
        prompt = (
            EXTRACT_PROMPT + "\n"
            "以下是初稿候選與獨立複核指出的修訂意見（置於 JSON 最前端的 revision_feedback，包含 major_issues 與 minor_issues）。"
            "嚴禁原封不動照抄 previous_entries；請逐項對照原句與經文確實修正所有指出的問題（包括補回遺漏段落、移除不符收錄條件的入口、"
            "合併過度切分的論證、修正經節與起訖邊界，或於全段確無目標章實質釋經時回傳空陣列 []；"
            "補回獨立專題段落（新經文或新子題）時應另立獨立延伸入口，勿將不同經文或主題硬併入相鄰入口成超長段；"
            "但切勿把短暫文法／翻譯插論、個人例證，或承接前文經節而缺乏獨立起聽前提的片段另立獨立入口——若無法獨立聽懂，應併回原入口（延展 positions[1]）或依收錄原則略去非釋經插曲；"
            "若遺漏的是同一入口的例證與回扣收束，應直接延展原入口的 positions[1]，不可把例證單獨切成新入口；"
            "若 minor_issues 明確指出某入口起訖句號差數句（即使該過渡／收尾句未掛論證節點），務必直接依指示調整該入口的 positions[0] 或 positions[1] 納入原句，不可原封不動保留舊句號），"
            "保留其餘已合格入口，並確保輸出嚴格滿足單一 source、節點在 positions 內及所有原話規則。"
        )
        payload = {"revision_feedback": feedback, **packet}
    answer = client.generate_json(prompt, json.dumps(payload, ensure_ascii=False), Candidates.model_json_schema())
    rows = Candidates.model_validate(answer).model_dump()["entries"]
    # Preserve the recorded reply. Only identical rows may collapse, never ID conflicts.
    unique = []
    for row in rows:
        if row not in unique:
            unique.append(row)
    return {**spec, "entries": unique, "index_version": audio["resume_version"],
            "candidate_origin": client.model, "request_packet_sha256": digest(payload)}


def boundary(sentences, position, transcript, *, edge):
    """Match complete indexed lines. A combined line has only its two outer timestamps."""
    index = position - 1
    sentence = sentences[index]
    matches = []
    for i, line in enumerate(transcript):
        if line['text'] == sentence['text']:
            matches.append((i, index, index + 1))
            continue
        parts = [part for part in line['text'].splitlines() if part.strip()]
        for offset, part in enumerate(parts):
            if part != sentence['text']:
                continue
            start = index - offset
            stop = start + len(parts)
            if start < 0 or stop > len(sentences):
                continue
            if (edge == 'start' and offset != 0) or (edge == 'end' and offset != len(parts) - 1):
                continue
            if all(s['source_id'] == sentence['source_id'] and s['text'] == text
                   for s, text in zip(sentences[start:stop], parts)):
                matches.append((i, start, stop))
    if len(matches) > 1:
        def has_context(match):
            i, start, stop = match
            for j, k in ((start - 1, i - 1), (stop, i + 1)):
                if 0 <= j < len(sentences) and 0 <= k < len(transcript):
                    neighbor = sentences[j]
                    if neighbor['source_id'] == sentence['source_id'] and neighbor['text'] == transcript[k]['text']:
                        return True
            return False
        matches = [match for match in matches if has_context(match)]
    if len(matches) != 1:
        raise ValueError(f"unresolved source sentence {sentence['sentence_id']}")
    return transcript[matches[0][0]]


def playback_segments(recording, start, end):
    """Intersect the entry with this recording's normal listening playlist, in playlist order."""
    segments = [[max(start, clip['start']), min(end, clip['end'])]
                for clip in recording['stretches']
                if not clip.get('left_out') and max(start, clip['start']) < min(end, clip['end'])]
    if (not segments or segments[0][0] != start or segments[-1][1] != end
            or any(prev[1] > following[0] for prev, following in zip(segments, segments[1:]))):
        raise ValueError('entry boundaries do not match the listening playlist')
    return segments


def compile_passage(selection, graph, audio, verses, *, candidate=False):
    if graph['change_set_id'] != selection['unit_revision'] or audio['passage'] != selection['audio_passage']:
        raise ValueError('argument unit or listening chapter changed')
    if selection.get('index_version', audio['resume_version']) != audio['resume_version']:
        raise ValueError('listening index changed')
    sentences = graph['sentences']
    sections = {s['passage']: s for s in audio['sections']}
    body_versions = {s['source_id']: s['body_sha256'] for s in graph.get('sources', [])}
    from backend.pipeline.chapter_slide_claims import digest

    result = []
    prior_ids = set()
    aliases = {}
    canonical = {}
    answered = {q["question_id"] for q in graph.get("question_states", [])
                if q.get("state") == "answered" and q.get("question_id")}

    def compile_entry(row):
        first, last = row['positions']
        if not 1 <= first <= last <= len(sentences):
            raise ValueError('invalid source sentence range')
        if not row['nodes'] or set(row['nodes']) - graph['nodes'].keys():
            raise ValueError('missing argument node')
        bad_nodes = [
            node for node in row['nodes']
            if not any(first <= p <= last for p in graph['nodes'][node].get('at', []))
        ]
        if bad_nodes:
            raise ValueError(f"cited node outside selected sentences ({row['id']} p=[{first},{last}]: {bad_nodes})")
        source = sentences[first-1]['source_id']
        if any(s['source_id'] != source for s in sentences[first-1:last]):
            raise ValueError(f"entry spans multiple recordings ({row['id']} p=[{first},{last}])")
        start_verse, end_verse = row['verses']
        if not selection['first_verse'] <= start_verse <= end_verse <= selection['last_verse']:
            raise ValueError(f"verse outside passage ({row['id']} v=[{start_verse},{end_verse}])")
        if row['id'] in prior_ids or (row.get('extension_of') and row['extension_of'] not in prior_ids):
            raise ValueError('duplicate entry or missing parent')
        section = sections.get(row['section'])
        if not section:
            raise ValueError('unknown listening section')
        recordings = [r for r in section['sermons'] if r['transcript_id'] == source and r.get('media_url')]
        if len(recordings) != 1:
            raise ValueError('no unique playable recording')
        recording = recordings[0]
        start = boundary(sentences, first, recording['transcript'], edge='start')['at']
        end = boundary(sentences, last, recording['transcript'], edge='end')['end']
        segments = playback_segments(recording, start, end)
        if row.get('segments', segments) != segments:
            raise ValueError('listening segments changed')
        if len(segments) > 1:
            # A citation in an omitted passage cannot support what the listener hears.
            def audible(position):
                if not first <= position <= last:
                    return False
                try:
                    line = boundary(sentences, position, recording['transcript'], edge='inside')
                except ValueError:
                    return False
                return any(lo <= line['at'] <= line['end'] <= hi for lo, hi in segments)

            if any(not any(audible(p) for p in graph['nodes'][n]['at']) for n in row['nodes']):
                raise ValueError('cited node has no verified sentence in the audible segments')
        pages = [page for page in timed_deck(recording)
                 if any(page['at'] < hi and page['at'] + page['seconds'] > lo for lo, hi in segments)]
        structure = {k: section[k] for k in ("unit_id", "unit_passage", "unit_label", "sub_unit_id",
                                            "continued", "passage", "label") if k in section}
        outline_sha = digest([structure, pages])
        if row.get('outline_sha256', outline_sha) != outline_sha:
            raise ValueError('slide or listening outline changed')
        return {
            **row, 'source': source, 'listening_unit': structure,
            **({'segments': segments} if len(segments) > 1 else {}),
            'slide_refs': [{'at': slide['at'], 'title': slide['title']} for slide in pages],
            'outline_sha256': outline_sha, 'recording': recording['source_id'],
            'unit_label': re.sub(r"^\d+\.\d+\s+", "", section['label']),
            'body_sha256': body_versions.get(source), 'audio_revision': recording.get('audio_revision'),
            'at': start, 'end': end, 'sentence_ids': [sentences[i-1]['sentence_id'] for i in (first,last)],
        }

    rejected = []
    for row in selection['entries']:
        try:
            entry = compile_entry(row)
        except ValueError as error:
            if not candidate:
                raise
            rejected.append({'entry': row, 'reason': str(error)})
            continue
        prior_ids.add(row['id'])
        parent = entry.get("extension_of", "")
        if parent in aliases:
            entry["extension_of"] = aliases[parent]
        # Only coalesce verified identical source spans. Shared verse numbers alone
        # cannot distinguish two questions that use the same reading.
        nodes = frozenset(entry["nodes"])
        questions = answered & nodes
        title = re.sub(r"[\s，。！？、：；,.!?:;]+", "", entry["title"])
        identity = ("question", next(iter(questions))) if len(questions) == 1 else ("title", title or entry["id"])
        key = (entry["section"], tuple(entry["positions"]), tuple(entry["verses"]),
               entry.get("extension_of", ""), nodes, identity)
        if key in canonical:
            aliases[entry["id"]] = canonical[key]
            continue
        canonical[key] = entry["id"]
        result.append(entry)
    compiled = {**selection, 'index_version': audio['resume_version'], 'entries': result,
                'text': {str(v): verses[str(v)] for v in range(selection['first_verse'], selection['last_verse']+1)}}
    if candidate:
        compiled['rejected_entries'] = rejected
    return compiled


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('selection', 'audio_index', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--generate', metavar='CALL_DIRECTORY', type=Path,
                        help='extract candidates from the unit with a recorded subscription request')
    args = parser.parse_args()
    selection = json.loads(args.selection.read_text())
    audio = json.loads(args.audio_index.read_text())
    graph = _read_unit_from_db(selection['series'], selection['unit'])
    if not graph:
        raise ValueError('published argument unit unavailable')
    if graph['change_set_id'] != selection['unit_revision'] or audio['passage'] != selection['audio_passage']:
        raise ValueError('selection scope does not match sources')
    verses = chapter(selection['book'], selection['chapter'])
    if args.generate:
        from backend.pipeline.chapter_exposition import chapter_client
        from backend.pipeline.chapter_slide_claims import RecordedClient
        scope = {k: selection[k] for k in ('book', 'chapter', 'first_verse', 'last_verse', 'series',
                                           'unit', 'unit_revision', 'audio_passage', 'slug', 'title')}
        client = RecordedClient(chapter_client('gpt-6.1-sol'), args.generate, once=True)
        selection = extract_entries(scope, graph, audio, verses, client)
    compiled = compile_passage(selection, graph, audio, verses, candidate=bool(args.generate))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', encoding='utf-8', dir=args.output.parent, delete=False) as tmp:
        json.dump(compiled, tmp, ensure_ascii=False, indent=2)
        tmp.write('\n')
    Path(tmp.name).replace(args.output)


if __name__ == '__main__':
    from backend.bible_study.paths import load_env
    load_env()
    main()
