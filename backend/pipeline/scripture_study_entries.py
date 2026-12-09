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
        if not any(lo <= line["at"] < line["end"] <= hi for lo, hi in audible_stretches):
            omitted_positions.add(pos)
    omitted_nodes = sorted(
        nid for nid, node in graph["nodes"].items()
        if node.get("at") and all(p in omitted_positions for p in node["at"])
    )
    return sorted(omitted_positions), omitted_nodes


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
    omitted_positions, omitted_nodes = omitted_markers(graph, audio)
    if omitted_positions:
        packet["omitted_positions"] = omitted_positions
    if omitted_nodes:
        packet["omitted_nodes"] = omitted_nodes
    return packet


EXTRACT_PROMPT = (
    "章號、投影片、單元標題與旁引僅供定位，絕不可僅憑投影片標註或單元歸屬建立入口。"
    "只收錄實際展開目標經文（target）的獨立釋經講解。"
    "例證、牧養勸勉、僅短暫順帶提到（如在講解他章經文時以「我再給你們看幾處聖經」之類花數十秒順帶旁引目標章某節與他章並列作佐證，或表示「幾個禮拜之後／日後再詳講」而預告延後講解）、或承接前文而單獨起聽欠缺語境的內容，不另設入口。"
    "結尾僅用約一分鐘簡短宣讀總結投影片並重述前段已完成結論的叮囑語（無新的獨立釋經展開），或僅順帶閱讀他卷經文並批評譯文文法隨即轉入翻譯史、未回扣目標經文的短暫插話，不另設入口。"
    "若整段皆無實際展開目標經文的獨立講解，必須回傳空陣列。\n"
    "先讀聆聽大單元、子單元、播放段 passage 及 continued 的關係，再對照同步投影片的標題、要點、經節、引文、註解、圖解來源，以及論證與原句，驗證主解經文、起點與收束。"
    "matched_positions 是與單元口述逐字相符的定位線索。"
    "換頁、投影片要點、只提一句或單獨聽不懂的論據與旁證本身不構成新入口，留在主題內。"
    "同一講解在大綱、投影片、論證及口述中反覆出現，只輸出一次；每個入口的 id 必須唯一，交卷前逐項核對，不得換 id 重列同一題。"
    "不得在主入口已涵蓋的口述範圍內，再把其中一段論據或旁引另切出重疊入口；只有確有各自獨立展開的不同問題時才分列，且各自的範圍、標題、導讀與節點須與實際口述一致。\n"
    "verses 只填該段實際展開講解的目標章起訖節（若同一入口連續或交互展開多個經節，例如從第 2 節講到第 12 節並逐一引用解析其中第 5、6、8、10、12 節，verses 必須涵蓋實際展開的全部起訖範圍如 [2, 12]，絕不可只填開頭小段如 [2, 4] 而遺漏後半實際詳解的經節）。選定 verses 前必須逐節對照 target 的和合本經文內容，確認所填經節確實記載口述正在講解的事件或主題，絕不可因 reading_matches 為空就直接照抄投影片或單元的 verses 標註（例如口述講空墳墓與復活見證、未講兵丁報信或賄賂時，不可沿用投影片標註的賄賂經節而漏掉空墓主段；若講者明確讀出或點名相鄰起始經節如「三節到五節」，verses 不可漏列該起始節；若屬承接父入口的延伸題 extension_of，而講者並未讀經或進入相隔數節之後的新經文，絕不可受投影片提示誤導而錯掛後續經節，必須保留在實際延伸的父題經節上；若延伸題本身藉他卷經文論證父題涵蓋的整段主題而非單一節，verses 應比照父入口的完整起訖範圍，不可無故窄化為單節）。嚴禁把與目標經文無關的旁引他章或他卷講解掛到目標章經節上；但若講者由目標經文直接引出核心神學、教會觀或門徒觀命題與爭議（包括緊接在結論之後以「為什麼錯？」「我們來看…」主動展開的聖經反駁、針對看似反例的經文如徒 13:48 所作的辨析護教、在講義或口述中明示將舉「下列經文」並逐一引他章他卷驗證字義的連續論證，以及由目標章主題提出核心神學問題並界定概念、彙整多卷對照經文的完整探討），並藉他卷經文持續論證、收束回扣本段經文主旨（如由經文引出預定論、自由意志、或由群眾棄主事件展開教會增長與忠心門徒培育的完整專題），此類回扣本段主旨的專題展開應收錄為本段的主入口延續或延伸入口（extension_of），不可誤判為單純牧養勸勉而回空陣列，也不可在「錯。」或反例辯析前過早截斷而只留開頭兩三分鐘就把核心論證丟棄；即使本單元未直接朗讀目標章經文（reading_matches 為空），只要講者明確承接目標章脈絡（包括緊接同章 previous_unit 之後，直接圍繞目標章核心概念——如「神的恩典」或「聖潔的真義」——藉他卷經文展開完整神學論證）、或明引目標章經文逐詞解析並藉他卷展開神學推論（例如緊接目標節之後直接援引他卷經文如羅 8:2–4 展開數分鐘完整神學論證並明示回扣本段核心主旨者，必須收錄為延續或延伸入口，不可因其大段援引他卷而遺漏；反之，若講者僅用一句話帶過目標章某節或明確延後表示「這個我們在後面的章節會慢慢講」，隨即轉入他章經文如羅 8:3 的獨立問答或個人例證，且全段始終未回扣目標節核心主旨、未展開目標節釋義者，絕不可將該他章問答旁支誤掛到目標節建題；亦不可把「他章問答脈絡中夾雜長篇個人例證、僅順帶用幾句澄清某個詞語（卻從未讀出或展開目標節、或同段問答前文已明言該問題留待後章再講、且起聽『所以』承接前段他章定義）」的片段誤建為目標節的獨立入口），仍屬目標章的有效專題入口，不可誤回空陣列。若輸入附有 previous_unit，可用它辨認本單元是否緊接前單元展開同章經文的核心專題（例如前單元講到目標章某節，本單元緊接著以他卷經文論證其神學或教會觀推論，應收錄為目標章有效專題入口；若與前單元及目標章皆無關，仍回空陣列）。反之，若本單元是承接他章（例如 previous_unit 屬於不同章）而順帶展開的跨經文詞義或神學專題附論，目標章某節只是與多處平行經文並列引用的佐證之一，講者並未實際展開目標章該節本身的脈絡與釋經，不可將該附論或後續一般神學論述掛為目標章入口或延伸入口，必須回空陣列；尤其當本單元錄音主講他章（例如講解羅 7 而 target 為羅 8），講者僅花一分鐘左右以「我再給你們看幾處聖經」將目標章某節與他章經文並列舉證、並明言「幾個禮拜之後再詳講」該目標章時，即使口述帶出該節字句或希臘文詞彙，亦屬典型短暫旁引與預告，必須回空陣列，不可誤切這幾十秒獨立建題。同樣地，即使 previous_unit 在同一章，若本單元主體是獨立的專題討論、譯詞爭議或教會歷史敘述，只在其中（例如段末數句）短暫引用目標章某節作為複習或例證、並未展開該節釋經，也不得藉那幾句旁引把整段單元掛到該節，必須回空陣列；但若講者明引目標章經文並逐詞解析或展開其核心神學論證（即使未先通讀全段且前後大量援引他卷經文延續該論題，例如解析原文詞義並藉他卷展開神學推論），則屬目標章的有效釋經與專題延續，不可誤回空陣列。嚴禁把 positions 拉長橫跨大段無關插敘或歷史故事（連入口自身 nodes 都跳過的大段內容）來硬湊首尾；亦嚴禁因專題講義或投影片將多章經文並列在同一綱要內，就把相鄰的他章獨立釋經（例如在目標節開講前或切換投影片轉講他章佐證經文之後）併入目標章入口的 positions。讀經但明確延後、未實際展開講解的經節不計入 verses；僅因簡短回顧前文詞句而提及前節時，不得把中間跳過或未展開的經節拉進 verses。更嚴禁因本段僅主解某節（或相鄰數節）、而把隔了數節以上的他節當作背景前提、舊事實對照或跨節跳躍引用，就把 verses 拉成跨越未講解經節（甚至屬於他單元範圍）的寬區間（應只標實際主解落點的經節）；亦不可因段落開頭用數十秒順帶旁引目標章他節作佐證、隨即轉入數分鐘生活牧養應用，就把整段錯掛到該旁引經節。"
    "reading_matches 列出整節讀經與口述序號的文字匹配提示，未匹配不代表沒讀，有匹配也不代表必有獨立講解。"
    "若明示連續讀完一段並作為同一主解事件展開，包含構成事件收束的經節，verses 填完整讀段的首節與末節（含末節），即使重點只在其中一句；核對所讀節數與末節減首節加一是否相符。"
    "但若開頭先通讀一大段、後續拆成多個入口分段講解，各入口的 verses 只填該入口實際展開講解的經節，首題不可把留待後段講解或從未講解的經節一併填入；"
    "惟若開頭在分段細講之前，先以完整篇幅展開全段的總體結構、辯駁脈絡或大綱釋經（例如先逐節拆解全段問答與論證結構，再分題細講各小段），該段總體結構釋經本身必須另立涵蓋全段經節的總覽入口，不可因後續已分拆子入口而將開頭整段總論遺漏。"
    "保留整個主解段落的首尾：若單元開頭數句即宣告本段經文主旨釋經並與結尾首尾呼應（例如先講全段責任主旨、再以「還有一個」展開其中子問題、最後回到同一主旨），開頭主旨釋經必須留在入口內，不可誤當牧養勸勉切掉導致後半失去語境並窄化 verses；若講解中途穿插較長例證（例如數十句故事或生活類比），無論位於開頭總論之後或中段論證之間，絕不可為了避開長例證而把例證前的總論／前提切掉，也不可在例證前過早截斷 positions[1] 而遺漏例證結束後講者回到經文所作的總結、列點與論證收束，必須將前提、該例證與例證後的收束完整包進同一入口並據實填寫對應經節；若一段落中段夾雜大段與釋經無關的個人生平、閒談或旁論（約數分鐘以上），不得為了前後兩段主題相同而把中間整段無關離題一併包進同一入口：若前後各有完整可獨立起聽的釋經段落，應拆為前後兩個入口（或只保留各自純淨的釋經起訖區間）；同樣地，若入口開頭為銜接簡短重述而連帶納入數分鐘與本題主旨無關的字詞旁論，應跳過該簡短重述與無關旁論，直接從真正展開本題的起點開始；反之，若入口已在完整收束後結束，其後才出現長達數分鐘的純個人作息、失聲閒談或無關的教會同鄉會／增長故事，絕不可把該大段離題閒談併入 positions[1]（即使結尾有一分鐘簡短拉回結語，亦應在離題前先收束）；但若在純見證或插話結束後，講者明確回到目標經文並展開前段未涵蓋的新釋經與收束論證，該後段新釋經必須另立入口收錄，不可遺漏；也不可只取關鍵引句，或因旁引與投影片列出較廣範圍就擴大。\n"
    "每個入口從 positions[0] 起聽須具備完整起聽語境，若段內回指前文所立的核心論證前提或圖示（如「我畫的那個圖」），positions[0] 必須往前包進該核心論證的起點（或緊接在前引出本段提問的鋪墊句），不可只截最後結論；也不可把屬於上一段收束的「因此，……」承接句誤納入下一段開頭；但不可為了單純詞語呼應而把整單元開頭通讀或無關插話併入本題；到 positions[1] 須有完整收束（包括轉入下一題或下一段之前的回扣總結段，以及跨他卷詞義討論結束後回到目標章作全段總結的收束段，不可在總結前過早截斷），並勿納入無關的轉場過渡語（包括切換投影片開啟下一題或他章經文的引題句）。"
    "同一單元的 sentences 可能橫跨多堂錄音（不同 source）；每個入口的 positions 首末句必須全部落在同一個 source 內，嚴禁跨越不同 source 的邊界。"
    "若同一主題橫跨多堂錄音續講（不同 source），因每個入口只能綁定單一 source，續講那一堂的實質展開必須另立屬於該 source 的入口（可以 extension_of 接在前堂主題之後，或各自針對該堂展開的子問題立題），不可因「不重列同題」而遺漏續講錄音；同樣地，若前堂先以他卷經文完整建立核心神學前提、並於後堂直接以此結論回扣並論證目標經文（例如前堂完整論證「良心的本質與校對」，後堂以此證明目標經文的意義），前堂也必須另立屬於該 source 的入口，不可因「不重列同題」或「前堂援引他卷」而遺漏其中任一整堂的實質論證；但若新堂只是簡短前情回顧（如開場幾句銜接上堂，或明示「把上禮拜所講的觀念簡單複習一下」並重用前週投影片重述同一套論證而未展開目標經文的新釋經），不另立續講或複習入口；但若講者雖在開頭或段中口頭謙稱「複習上週內容」，實則以完整數分鐘深入定義核心神學詞彙、反駁神學誤解並回應聽眾疑問（且後續入口直接沿用其前提），此段屬於實質釋經，絕不可因「複習」字眼而整段遺漏；同樣地，續講錄音開頭（標有「（續）」）若以數分鐘完整連讀經文並首次正面回答前堂尚未交代的核心釋經問題（即使後段曾簡要重提「我剛纔已經說過了」），必須收錄該段開頭主解本身，絕不可因前堂同題或後段重提而遺漏；反之，若前堂因時間將盡僅簡短起頭約一分鐘、後堂才從頭重講並完整展開同一經節而前堂並無超出後堂的獨立內容，只保留後堂完整入口，不可把簡短前堂設為主入口並重複立題。"
    "輸出 section 使用對應實際播放段的 passage（包括續講），一個 section 可有多個獨立問題。"
    "nodes 列出的每一個節點，其 at 必須至少有一個句號落在該入口自己的 positions[0]..positions[1] 閉區間內（且位於可聽段內，非 left_out）；延伸題也不可引用只出現在父題範圍內的節點；若輸入含有 omitted_positions 或 omitted_nodes，這些句號與節點位於已剪除片段，不可選作 positions 邊界，也不可列入 nodes。\n"
    "先定主解起訖節 verses、同講單一 source 內的口述首末句序號 positions 和區間內依據的 nodes，再擬繁體中文短題 title（可獨立理解且實際回答的原問題可摘用，其餘用中性主題；標題與導讀須嚴格貼合本段自身實際使用的名詞與神學表述，不可借用下一段才區分的新概念，也不可套用講者在本段並未採用的術語如「因信稱義」，亦不可把僅在經文朗讀帶出、留待後續入口才展開的後半句寫成該入口主標題）。"
    "intro 給一句緊扣該段實際口述與經文的聆聽線索，涵蓋該段真實起聽與收束（包括段末總結或呼召）的重點，嚴禁超出原話或引入本段未提及的人物、經句與推論；來自他講或編輯整理的圖只作導航，頁面用語不能當作本講原話。"
    "只作延伸的題列在主題之後，以 extension_of 指向排在前面的既有 id，其餘填空字串。"
)


def extract_entries(spec, graph, audio, verses, client, *, feedback=None, previous_unit=None):
    """Generate a blind candidate, or a bounded revision when minor review feedback is supplied."""
    from backend.pipeline.chapter_slide_claims import digest

    packet = study_packet(spec, graph, audio, verses, previous_unit=previous_unit)
    if feedback is None:
        prompt, payload = EXTRACT_PROMPT, packet
    else:
        prompt = (
            EXTRACT_PROMPT + "\n"
            "以下是初稿候選與獨立複核指出的局部微調意見（minor）。"
            "只針對列出的意見修正對應入口的起訖邊界、經節或導讀措辭，保留其餘已合格入口，"
            "並確保輸出仍嚴格滿足單一 source、節點在 positions 內及所有原話規則。"
        )
        payload = {**packet, "revision_feedback": feedback}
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
        if any(not any(first <= p <= last for p in graph['nodes'][node].get('at', [])) for node in row['nodes']):
            raise ValueError('cited node outside selected sentences')
        source = sentences[first-1]['source_id']
        if any(s['source_id'] != source for s in sentences[first-1:last]):
            raise ValueError('entry spans multiple recordings')
        start_verse, end_verse = row['verses']
        if not selection['first_verse'] <= start_verse <= end_verse <= selection['last_verse']:
            raise ValueError('verse outside passage')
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
                return any(lo <= line['at'] < line['end'] <= hi for lo, hi in segments)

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
