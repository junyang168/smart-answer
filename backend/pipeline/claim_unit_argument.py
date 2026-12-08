"""Generate unit-wide argument candidates from source-bound groups and their native Claims."""

from collections import defaultdict
import fcntl
import hashlib
import json
from pathlib import Path

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import claim_unit_plan as unit
from backend.pipeline import evidence_refresh as artifacts


def load_plan(folder):
    folder = Path(folder)
    manifest = unit.UnitManifest.model_validate_json((folder / "unit-manifest.json").read_bytes())
    first = manifest.sources[0]
    return unit.UnitContext.load(folder, first.source_id, folder / first.file)


def group_passages(context):
    """Keep discontinuous teaching together, but never join a gap in a quotation."""
    groups = defaultdict(list)
    sentences = context.reading.sentences
    runs = context.plan["runs"]
    for index, run in enumerate(runs):
        end = runs[index + 1]["first"] - 1 if index + 1 < len(runs) else len(sentences)
        passages = groups[run["group"]]
        for pos in range(run["first"] - 1, end):
            row = sentences[pos]
            if (not passages or pos != passages[-1]["positions"][-1]
                    or row["paragraph"] != passages[-1]["paragraph"]
                    or row["source_id"] != passages[-1]["source_id"]
                    or row["modality"] != passages[-1]["modality"]
                    or row["modality"] == "visual"
                    or row["start"] != passages[-1]["end"]):
                passages.append(dict(key=f"R{pos + 1:04d}", source_id=row["source_id"],
                    paragraph=row["paragraph"], modality=row["modality"], text="", positions=[]))
            passage = passages[-1]
            passage["text"] += (f"[投影片 {row['visual_locator']}]"
                                if row.get("native_slide") else row["text"])
            passage["end"] = row["end"]
            passage["positions"].append(pos + 1)
    return dict(groups)


SLIDE_INSTRUCTION = (
    "投影片 Markdown 與附件依事件及原段定位，投影片文字不是逐字口述。"
    " 附圖按 slide_images 的事件順序排列，以 source_id 和 before_paragraph_id 對照 slide_paragraphs。"
    "把圖上承擔推理的關係連回原段；引用圖中文字或布局時標明來自圖，並區分教授引述與認同的看法。"
)


class UnitSlides:
    """Pair each API slide event with its Editor paragraph and the exact model image."""
    def __init__(self, reading):
        self.by_paragraph = defaultdict(list)
        self.images = {}
        rendered = {}
        for row in reading.sentences:
            if "visual_locator" not in row:
                continue
            item, locator = row["source_id"], row["visual_locator"]
            if row.get("native_slide"):
                slide = reading.native_slides[item, locator]
                info = dict(source_id=item, paragraph=row["paragraph"], paragraph_id=row["paragraph_id"],
                            locator=locator, time_ms=slide["time_ms"], input_form=slide["input_form"],
                            material_sha256=slide["material_sha256"])
                if "markdown" in slide:
                    info["markdown"] = slide["markdown"]
                else:
                    digest = slide["payload_sha256"]
                    if digest not in self.images:
                        self.images[digest] = unit.argument_source.native_png_bytes(slide)
                    info["png_sha256"] = digest
                self.by_paragraph[item, row["paragraph"]].append((info, None))
                continue
            block, paragraph_text = reading.slide_blocks[item, locator]
            if block.raw_sha256 not in rendered:
                png = unit.extraction._render_visual_png(block)
                png_sha = hashlib.sha256(png).hexdigest()
                rendered[block.raw_sha256] = png_sha
                self.images[png_sha] = png
            info = dict(source_id=item, paragraph=row["paragraph"], before_paragraph_id=row["paragraph_id"],
                        locator=locator, svg_sha256=block.raw_sha256, time_ms=row["slide_time_ms"],
                        confirmed=row["confirmed"], png_sha256=rendered[block.raw_sha256])
            self.by_paragraph[item, row["paragraph"]].append((info, paragraph_text))

    def for_rows(self, rows):
        slides, paragraphs, markdown = [], [], []
        for key in dict.fromkeys((r["source_id"], r["paragraph"]) for r in rows):
            events = self.by_paragraph.get(key)
            if events:
                info, text = events[0]
                if text is not None:
                    paragraphs.append(dict(source_id=key[0], paragraph=key[1],
                                           paragraph_id=info["before_paragraph_id"], text=text))
                for event, _ in events:
                    (markdown if "markdown" in event else slides).append(event)
        payload = {"slide_images": slides} if slides else {}
        if paragraphs:
            payload["slide_paragraphs"] = paragraphs
        if markdown:
            payload["slide_markdown"] = markdown
        return payload

    def call(self, root, ports, task, content, contract, prompt, verify):
        events = content.get("slide_images", [])
        if not events:
            return creation.call(root, ports, task, content, contract,
                                 prompt + (SLIDE_INSTRUCTION if content.get("slide_markdown") else ""), verify)
        # The Nth attachment corresponds to the Nth event, including repeated assets.
        paths = []
        for event in events:
            digest = event["png_sha256"]
            path = root / "images" / f"{digest}.png"
            unit.extraction._atomic_artifact_write(path, self.images[digest])
            paths.append(path.resolve())
        return creation.call(root, ports, task, content, contract, prompt + SLIDE_INSTRUCTION, verify,
                             image_paths=paths)


REBIND_RULE = (
    "每条Claim的conclusion_anchor必须是owned_paragraphs里某一段他口述的原话，verbatim_excerpt逐字取自该段；"
    "投影片上的字不算。若他对这张图的解释不在本组的段落里（属于别的组），本组不为它建Claim。")


def unbound_conclusion(candidates, paragraphs, by_key):
    """The first reason a candidate's conclusion is not his own words in the supplied passages, or ''."""
    for i, c in enumerate(candidates):
        anchor = c["conclusion_anchor"]
        key, quote = anchor["segment_index"], anchor["verbatim_excerpt"]
        if key not in by_key:
            return f"第{i + 1}条的segment_index {key} 不在owned_paragraphs里"
        if not quote.strip():
            return f"第{i + 1}条的verbatim_excerpt是空的"
        if quote not in paragraphs[key]:
            return f"第{i + 1}条的verbatim_excerpt「{quote[:30]}」不在段落{key}的口述原话里（可能取自投影片文字）"
        if not c["statement"].strip():
            return f"第{i + 1}条的statement是空的"
        if c["existing_claim_id"] is not None:
            return f"第{i + 1}条引用了已有Claim"
    return ""


def extract_claims(root, context, group, passages, ports, slides):
    paragraphs = {p["key"]: p["text"] for p in passages}
    by_key = {p["key"]: p for p in passages}
    prompt = creation.CLAIMS + (
        " 本次是单元内的一个论证组。每个R编号是一段连续原话，可能跨讲回到同一问题。"
        "related_ranges的first/last和conclusion_anchor的segment_index只能选owned_paragraphs的R编号。"
        "仅在结论确有讲出的地方锚定。单纯场务或留待解答的问题可没有Claim。"
        "涉及原文词义、文法或译本辨析时，完整保留教授点名的关键语法特征与所评译本用词，勿泛化省略。"
        "不得替教授给语法术语加教科书定义，不得带入讲员未亲口说出的神学或历史百科专名与头衔，也不得自行补写未说过的排他、对比、目的或阐释性半句（如「从而……」「以便……」「表示……」「并非……」）。"
        "讲员用反问表达强烈否定时须改写为明确否定句（勿用「不就是」），全称否定勿擅自加「整个」「全部」缩小范围。"
    ) + SPEAKER_RULE
    content = {"group": group, "owned_paragraphs": paragraphs, "existing_claims": {},
               "sources": {p["key"]: [p["source_id"], p["paragraph"], p["modality"]] for p in passages}}
    content.update(slides.for_rows(passages))
    # A slide can reach a group that owns only the first sentences of its paragraph, while his
    # explanation of it belongs to the next group (#913: the 115:52 diagram in a group that never
    # heard it explained). The model then anchors a Claim on the picture's text. That reply breaks
    # the output contract, so it is sent back once with the reason; the same Claim is made in the
    # group that owns his words. A second rejection still stops the unit.
    for attempt in (1, 2):
        reply = slides.call(root, ports, "creation_claims", content, creation.schemas()["claims"],
                            prompt, context.reading.verify)
        candidates = reply["candidates"]
        repairs = creation.calibrate(candidates, paragraphs)
        problem = unbound_conclusion(candidates, paragraphs, by_key)
        if not problem:
            break
        if attempt == 2:
            raise ValueError("Claim conclusion is not bound to its supplied passage: " + problem)
        content = {**content, "rejected_reply": {"reason": problem, "rule": REBIND_RULE}}
    keys = list(paragraphs)
    for c in candidates:
        anchor = c["conclusion_anchor"]
        key = anchor["segment_index"]
        quote = anchor["verbatim_excerpt"]
        related = creation.ranges(c["related_ranges"], keys)
        if key not in related:
            raise ValueError("Claim ranges omit the conclusion")
        p = by_key[key]
        if p["modality"] != "spoken":
            raise ValueError("Claim conclusion must cite his own words")
        start = paragraphs[key].index(quote) + context.reading.sentences[p["positions"][0] - 1]["start"]
        c["at"] = [i for i in p["positions"] if context.reading.sentences[i-1]["end"] > start
                   and context.reading.sentences[i-1]["start"] < start + len(quote)]
        c["group"] = group
        c["source_id"] = p["source_id"]
        c["paragraph"] = p["paragraph"]
    artifacts.save(root / "quote-calibration.json", repairs)
    return candidates


def run(plan_dir, root, ports):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "unit-argument.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        context = load_plan(plan_dir)
        groups = group_passages(context)
        artifacts.save(root / "intent.json", dict(unit_plan_sha256=artifacts.digest(context.plan),
                       sources=context.reading.sources, model=ports.identity["gpt"]))
        claims = {}
        slides = UnitSlides(context.reading)
        for i, (name, passages) in enumerate(groups.items(), 1):
            for c in extract_claims(root / f"group-{i:02d}", context, name, passages, ports, slides):
                claims[f"C{len(claims) + 1:03d}"] = c
        artifacts.save(root / "claims.json", claims)
        return connect(root, context, claims, ports, slides)


# Who is speaking (#889 pattern check: 35 graded cases across 2011–2021 where another
# speaker's words, or a different strength, were written as his own judgement).
SPEAKER_RULE = (
    "分清說話的人。陳述寫他自己的判斷；不是他的話，不寫成他的判斷："
    "他念出的經文寫成經文說的（「24:36說……」），他接著的解釋才是他的判斷，經文字面與他的解釋不同時照他的解釋寫；"
    "他明確以「保羅說／作者在某章說」轉述聖經作者論述時，須保留「保羅說……」等引述主語，不刪去主語直接寫成講員個人斷言；"
    "聽眾的話、問答或插話中的提問與質疑（如「my question is…」）、他轉述別人的話（「有人跟我講」）、或他代述軟弱良心／反方內心推論隨即反駁的聲音（如「良心責備你，所以你不應該吃」，接著說「保羅說 no」）不是他的判斷，須明寫「聽眾提問／質疑」「他人看法」或「被反駁的錯誤推論」，絕不可寫成教授的主張（Claim），除非他明說同意；"
    "他講自己的事（「我是神學教授，神要跟我算帳」）不改寫成講所有人；"
    "耶穌對某人說的話，或他用耶穌的口吻對經文中某人說的話（「你好好的計算計算」「你的優先次序要搞清楚」），"
    "寫成耶穌對那人說的，不改寫成對所有人的教導，除非他明說推及聽眾；"
    "凡他反問嘲諷、舉誇張笑話或轉述並明說錯誤／不可能的說法（如「有人住嗎？地底下啊？」「把骨髓剖開」「挖山洞不能睡覺」），"
    "禁止建為 kind=\"question\" 或中性疑問句（「是否……？」「會不會……？」），須建為 kind=\"position\" 並明寫是講員駁斥的錯誤說法或誇張誤解，再以 refutes 連向它；"
    "凡他明確反對或主張改換的用語（如「不要用稱義，應改為成為義」），禁止在他的主張裡反過來用被他反對的舊詞；"
    "不把描述性或容許性陳述（「可以」「保羅這樣傳」）拔高為普遍規範（「要」「必須」）；個人經驗觀察與轉折（「可是我發現到」）須保留其觀察口徑，不改寫成前文神學定義推出的結論；"
    "他說的「只有」「決定性」「絕對」照原強度保留。"
)


# The Claim prompt (creation.CLAIMS) already treats bare criticism as a digression; the connection step adds
# new nodes too, and without this it wrote 「十八世紀末英國一群人想出來的」 back in as evidence (#889).
DIGRESSION_RULE = (
    "他批評別人卻沒有給經文或推理、只是評論，不建節點；說出對方為什麼錯（動機、身份、來歷、不懂什麼）不算依據，"
    "依據是證明對方說法錯的經文或推理。他教聽眾讀經的原則（如「看前文後理」）不是題外話，照常保留。"
    "課程進度安排、場務預告或延後說明（如「這段先不講，明天再談」「現在講太早，等一下再串起來」「這段留到後面再看」）不是論證，不建 question 或其他節點。"
)

TEXT = {"type": "string"}
POSITIONS = creation.array({"type": "integer"})
EDGE_TYPES = ["supports", "answers", "refutes", "qualifies", "illustrates", "contextualizes"]
GRAPH = creation.schema("unit_argument", {
    "new_nodes": creation.array(creation.object_schema({
        "id": TEXT, "kind": {"type": "string", "enum": ["evidence", "observation", "example", "position", "question", "claim"]},
        "statement": TEXT, "at": POSITIONS})),
    "edges": creation.array(creation.object_schema({
        "from_id": TEXT, "to_id": TEXT, "relation": {"type": "string", "enum": EDGE_TYPES},
        "reason": TEXT, "at": POSITIONS,
        "attribution": {"type": "string", "enum": ["explicit", "direct_inference", "editorial"]}})),
    "question_states": creation.array(creation.object_schema({
        "question_id": TEXT, "state": {"type": "string", "enum": ["answered", "partly_answered", "open"]},
        "remaining": TEXT})),
    "gaps": creation.array(creation.object_schema({"description": TEXT, "at": POSITIONS})),
})
GRAPH_PROMPT = (
    "你是讲课记录的论证整理者。输入为同一阅读单元按录音顺序逐句编号的真实原文、各组已生成的Claim、"
    "原先留题的节点。还原教授怎样从问题走到答案。先从开题追到后来真正作答的地方，再从最终判断倒查承重前提。"
    "解释每条承接究竟证明目标中的哪一部分，以及为什么。若一段推理先提出困难，后面有解释消除了它，"
    "把困难保留为question，解释用answers指向它，并将该解释连到它支持的下一步；明示两端如何相容。"
    "按本题实际讲法还原每一支理由所支持的判断、反驳的看法或限定的结果。若几支共同回答一个问题，"
    "保留各自通向该问题的路线；仅有共同主题不足以互相证明。教授直接作判断时可只有一个节点。"
    "若教授先明确提出解经方法、阅读原则或平行经文互查等桥接前提，再据以引入后续经文分析或跨卷书论证，"
    "除必要的illustrates外，须用contextualizes将该方法前提连向它所引入的论证，明示过渡理由，勿只留成独立旁支。"
    "凡教授先宣告多点框架（「有五种方法」「神的国还有第二个重要意义」）或显性类比（「就像前面神国度的分别」），"
    "须把各分点或类比两端以supports或contextualizes连回总领主张，勿留成互不相连的孤立段落。"
    "现有C和Q编号直接引用，不重复生成。new_nodes用于缺的证据、关键中间步骤、独立插问、例证、"
    "对方看法与来源确实讲出但各组遗漏的主张。给每个新节点唯一编号N1、N2等。"
    "设想读者只见节点陈述与关系说明，看不到原句：保留支撑判断的具体依据、限定和插问自己的答案。"
    "涉及原文词义、文法或译本辨析时，完整保留教授点名的关键语法特征及所评各译本用词，勿泛化改写或省略；教授亲口界定的历史时期、语言专名与时间跨度亦须保留其名称及与后续例证的承接关系。"
    "不得替教授给语法术语加教科书定义，不得带入讲员未亲口说出的神学或历史百科专名与头衔，也不得自行补写未说过的排他、对比、目的或阐释性半句（如「从而……」「以便……」「表示……」「并非……」「不能只凭……」）。"
    "讲员用反问表达强烈否定时须写成明确否定句（勿用「不就是」），全称否定勿擅自加「整个」「全部」缩小范围。"
    "若有例证，说清故事说明哪一点；教授亲自把它用到什么对象、处境或行动，或排除了什么推论，就具体保留。"
    "讲道中顺口的谐音笑话、纯粹幽默插曲或场务过渡不得接入主论点作supports或illustrates；"
    "宏观总括句（「所以从这里可以看到……」等）应指向它所总括的核心论点或多条前提，勿窄化错接成仅由紧邻上一句单点支撑；"
    "同一对节点之间不得互指双向supports/illustrates。"
    "顺带提及的生活应用除非与本单元核心论证强关联，否则只需在例证或说明里简提，不单独升格为claim；但教授在段末据前文论证提出的严肃规范性警告、属灵责任归结或悔改呼召属于核心落点，必须抽为独立claim并连上前提，绝不可略过。"
    "凡教授连续以「因为……所以……」建立的因果推论链，须拆出前提与结论并以supports相连，勿压平为逗号并列的单一孤立节点。"
    "凡教授明言「所以他的话可以信／因为医生说……」而引用的专家资历、机构头衔、医生说法或亲身经历例证，以及反复强调的读经原则（如「读圣经要细看、不可马虎大约看」），属于承重前提或核心教导，须保留并连向所支撑的判断，勿只留结论而删去凭据。"
    "切勿把某段经文或事例跳过其紧邻的实际结论，错连去支撑别段才出现的结论或警告（每条supports边的依据必须确实在原文中用来推出该目标结论）；若教授显性以「跟某经文完全一样／也谈到／照样」串连跨章节或跨卷书论证，须保留该桥接前提并连向目标主张，勿留成孤立节点。"
    "故事中人物的行为与教授的教导分开。若支持跨讲，分别指明原来的起点与后来的作答，"
    "不能用后来重述抹掉原来的留题。只引用输入句号的整数位置，at可列多句。"
    "证据、例子等指向受支持或被说明的节点，回答指向问题节点。重要推理应能沿这些边直接走通。"
    "reason应写成可核对的中文判断，讲清如何推出，每条边也列支持该关系的原文句号。"
    "边理由（reason）只说明当前两端节点间的实际推论，不得弱化原断言强度、不得夹带其他段落的后续推论，也不得把描述性成因改写成规范性要求；教授用归谬或反问反驳某看法时，应建节点并用refutes指向该反方立场；归谬论证中条件推论与现实反例共同指向被反驳的前提或读法，勿把现实反例连成反驳条件推论本身。"
    "每个新节点若为claim，其at只引作出这个判断的那一讲；跨讲的支持另建边。"
    "explicit表示教授实际说明此关系，direct_inference表示其所述步骤可直接推出，编辑联系应标editorial。"
    "所有question都填状态，未答的保留未答，不补答案。gaps只列读过原文后仍无法落实的必要承接。"
    "输出前逐一核对全部Claim与新增节点：凡在原文中承接前文或总括后文（如权威取舍、跨经文互证、因果归结、对比呼应）的节点，绝不可留成0条连边的孤立分量，必须用supports、contextualizes或qualifies连回所承接的前提或总领主张并写清衔接理由；仅在原文确实独立无承接时才可不连。"
    "不要为把图连满而强加关系，不用任何外部资料。"
)
# Items he announces and then takes one by one (#921: 太 8:1–17 「三個耶穌治病的插曲」 — only the
# long centurion story got a node; the leper and Peter's mother-in-law lived only inside the summary
# Claim's sentence, anchored where he said they were chosen, so no listener step could reach them).
ENUMERATION_RULE = (
    "他先宣告一组分项（如「三个耶稣治病的插曲」「有两个问题」），再依次讲各项时，每一项各有一个节点："
    "事例用example，论点用claim；at从他开始讲这一项的那一句起，列他讲这一项的句子；"
    "用illustrates或supports连向宣告或总括这组分项的节点，reason说明这一项是第几项。"
    "某一项已有节点就直接用，不重复建。不要只把各项写进总括节点的陈述里。"
    "他没有宣告成组、只是顺口带过的几件事，不按本条拆分。"
)

# What the connection step actually sends; _request_bytes measures the same text.
CONNECTION_PROMPT = GRAPH_PROMPT + SPEAKER_RULE + DIGRESSION_RULE + ENUMERATION_RULE


def check_positions(values, length):
    if (not values or len(set(values)) != len(values)
            or any(type(i) is not int or not 1 <= i <= length for i in values)):
        raise ValueError(f"invalid unit evidence positions: {values}")


def bind_graph(reading, claims, questions, answer):
    sentences = reading.sentences
    nodes = {cid: {"kind": "claim", "statement": c["statement"], "at": c["at"]} for cid, c in claims.items()}
    nodes.update(questions)
    for item in answer["new_nodes"]:
        key = item["id"]
        if not key.strip() or key in nodes or not item["statement"].strip():
            raise ValueError(f"invalid or duplicate unit node {key}")
        nodes[key] = {k: v for k, v in item.items() if k != "id"}
    for key, node in nodes.items():
        check_positions(node["at"], len(sentences))
        if node["kind"] == "claim" and len({sentences[i-1]["source_id"] for i in node["at"]}) != 1:
            raise ValueError(f"Claim {key} spans multiple lecture identities")
    edges = set()
    support_pairs = set()
    answered = set()
    for link in answer["edges"]:
        a, b, rel = link["from_id"], link["to_id"], link["relation"]
        signature = (a, b, rel, link["reason"].strip(), tuple(sorted(link["at"])))
        if a not in nodes or b not in nodes or a == b or signature in edges or not link["reason"].strip():
            raise ValueError(f"invalid unit edge {a} {rel} {b}")
        if rel in {"supports", "illustrates"}:
            if (b, a) in support_pairs:
                raise ValueError(f"bidirectional conflicting support/illustrate edge between {a} and {b}")
            support_pairs.add((a, b))
        check_positions(link["at"], len(sentences))
        edges.add(signature)
        if rel == "answers":
            if nodes[b]["kind"] != "question":
                raise ValueError("an answer must point to a question")
            if link["attribution"] != "editorial":
                answered.add(b)
    states = answer["question_states"]
    wanted = {key for key, node in nodes.items() if node["kind"] == "question"}
    if len(states) != len(wanted) or {r["question_id"] for r in states} != wanted:
        raise ValueError("every unit question needs one disposition")
    for row in states:
        if (row["state"] != "open") != (row["question_id"] in answered):
            raise ValueError("question disposition disagrees with source-backed answer edges")
        if row["state"] != "answered" and not row["remaining"].strip():
            raise ValueError("open question needs its unresolved part")
    for gap in answer["gaps"]:
        check_positions(gap["at"], len(sentences))
        if not gap["description"].strip():
            raise ValueError("unit gap needs a description")
    return nodes


def _encode_sentence_lines(rows, start_idx, end_idx):
    lines = []
    previous = None
    for i in range(start_idx, end_idx):
        row = rows[i]
        location = (row["source_id"], row["paragraph"], row["modality"])
        if location != previous:
            lines.append(list(location))
            previous = location
        text = f"[投影片 {row['visual_locator']}]" if row.get("native_slide") else row["text"]
        lines.append([i + 1, text])
    return lines


def _request_bytes(ports, content):
    prompt = CONNECTION_PROMPT + (SLIDE_INSTRUCTION if content.get("slide_images") or content.get("slide_markdown") else "")
    req = dict(identity=ports.identity["gpt"], system=prompt,
               input={"task": "creation_unit_connections", **content}, schema=GRAPH)
    return len(json.dumps(req, ensure_ascii=False).encode())


def connect(root, context, claims, ports, slides=None):
    slides = slides or UnitSlides(context.reading)
    rows = context.reading.sentences
    questions = {f"Q{i:03d}": dict(kind="question", statement=q["question"], at=[q["at"]])
                 for i, q in enumerate(context.plan["questions"], 1)}
    compact = {cid: {"statement": c["statement"], "group": c["group"], "at": c["at"],
                     "question": c["answers_question"], "support_hint": c["support_hint"]}
               for cid, c in claims.items()}
    full_lines = _encode_sentence_lines(rows, 0, len(rows))
    full_content = {"sentences": full_lines, "claims": compact, "questions": questions, **slides.for_rows(rows)}
    if _request_bytes(ports, full_content) <= creation.f.GPT_BYTES:
        answer = slides.call(root / "connections", ports, "creation_unit_connections",
                               full_content, GRAPH, CONNECTION_PROMPT, context.reading.verify)
        try:
            nodes = bind_graph(context.reading, claims, questions, answer)
        except ValueError as exc:
            retry_content = {**full_content, "previous_validation_error": str(exc)}
            if _request_bytes(ports, retry_content) > creation.f.GPT_BYTES:
                raise
            answer = slides.call(root / "connections-retry-01", ports, "creation_unit_connections",
                                   retry_content, GRAPH, CONNECTION_PROMPT, context.reading.verify)
            nodes = bind_graph(context.reading, claims, questions, answer)
    else:
        merged_nodes = {}
        merged_edges = []
        edge_sigs = set()
        merged_states = {}
        merged_gaps = []
        start = 0
        batch = 0
        while start < len(rows):
            batch += 1

            def batch_content(end):
                content = {
                    "sentences": _encode_sentence_lines(rows, start, end),
                    "claims": compact,
                    "questions": questions,
                    **slides.for_rows(rows[start:end]),
                }
                if merged_nodes or merged_edges:
                    content["earlier_nodes"] = list(merged_nodes.values())
                    content["earlier_edges"] = merged_edges
                return content

            low, high = start + 1, len(rows)
            if _request_bytes(ports, batch_content(low)) > creation.f.GPT_BYTES:
                raise ValueError("unit connections request cannot fit one sentence with its argument context")
            while low < high:
                mid = (low + high + 1) // 2
                if _request_bytes(ports, batch_content(mid)) <= creation.f.GPT_BYTES:
                    low = mid
                else:
                    high = mid - 1
            end = low
            part = slides.call(root / f"connections-{batch:02d}", ports, "creation_unit_connections",
                                 batch_content(end), GRAPH, CONNECTION_PROMPT, context.reading.verify)
            for node in part["new_nodes"]:
                nid = node["id"]
                if nid in claims or nid in questions:
                    raise ValueError(f"unit connections batch {batch} collided with fixed node {nid}")
                if nid in merged_nodes:
                    prev = merged_nodes[nid]
                    if (prev.get("kind"), prev.get("statement"), sorted(prev.get("at") or ())) != (
                        node.get("kind"), node.get("statement"), sorted(node.get("at") or ())
                    ):
                        raise ValueError(f"unit connections batch {batch} redefined existing node {nid}")
                else:
                    merged_nodes[nid] = node
            for link in part["edges"]:
                sig = (link["from_id"], link["to_id"], link["relation"],
                       link["reason"].strip(), tuple(sorted(link["at"])))
                if sig not in edge_sigs:
                    edge_sigs.add(sig)
                    merged_edges.append(link)
            for row in part["question_states"]:
                merged_states[row["question_id"]] = row
            merged_gaps.extend(part["gaps"])
            start = end
        answer = {
            "new_nodes": list(merged_nodes.values()),
            "edges": merged_edges,
            "question_states": list(merged_states.values()),
            "gaps": merged_gaps,
        }
        nodes = bind_graph(context.reading, claims, questions, answer)
    result = dict(version="unit_argument_candidate_v1", status="candidate_with_gaps" if answer["gaps"] else "candidate",
                  unit_plan_sha256=artifacts.digest(context.plan), sources=context.reading.sources,
                  sentences=rows, group_runs=context.plan["runs"], claims=claims, nodes=nodes, edges=answer["edges"],
                  question_states=answer["question_states"], gaps=answer["gaps"], production_writes=0)
    if getattr(context.reading, "native_slides", None):
        result["native_slide_sources"] = [
            dict(slide, locator=locator, source_id=sid) for (sid, locator), slide in context.reading.native_slides.items()
        ]
    context.reading.verify()
    artifacts.save(root / "unit-argument.json", result)
    artifacts.save(root / "unit-argument-reading.json", blind_reading(result))
    receipt = {"candidate_sha256": artifacts.digest(result), "nodes": len(nodes), "edges": len(answer["edges"]),
               "claims": sum(n["kind"] == "claim" for n in nodes.values()), "sentences_read": len(rows),
               "groups_read": len({r["group"] for r in context.plan["runs"]}), "status": result["status"]}
    artifacts.save(root / "unit-argument-receipt.json", receipt)
    (root / "unit-argument.md").write_text(render(result, receipt), encoding="utf-8")
    return receipt

def blind_reading(candidate):
    """Expose argument content without transcript fields, anchors, or retrieval paths."""
    return {
        "nodes": {key: {"kind": node["kind"], "statement": node["statement"]}
                  for key, node in candidate["nodes"].items()},
        "edges": {f"E{i}": {key: edge[key] for key in
                  ("from_id", "to_id", "relation", "reason", "attribution")}
                  for i, edge in enumerate(candidate["edges"], 1)},
        "question_states": [{key: row[key] for key in ("question_id", "state", "remaining")}
                            for row in candidate["question_states"]],
        "gaps": [gap["description"] for gap in candidate["gaps"]],
    }


def render(candidate, receipt):
    """A readable projection of the frozen candidate; no editorial rewriting."""
    rows = candidate["sentences"]

    def sources(positions):
        return "、".join(dict.fromkeys(
            f'{rows[i-1]["source_id"]} {rows[i-1]["paragraph"]} {rows[i-1]["time"]}' for i in positions))

    def quotes(positions):
        return [f'> {rows[i-1]["text"]}（{rows[i-1]["source_id"]} {rows[i-1]["sentence_id"]}）' for i in positions]

    lines = ["# 单元论证候选", "", f'候选摘要值 `{receipt["candidate_sha256"]}`', "", "## 全部 Claim", ""]
    for key, node in candidate["nodes"].items():
        if node["kind"] == "claim":
            lines.extend([f'- **{key}** {node["statement"]}（{sources(node["at"])}）'])
    lines.extend(["", "## 问题、依据和例证", ""])
    for key, node in candidate["nodes"].items():
        if node["kind"] != "claim":
            lines.append(f'- **{key}** ({node["kind"]}) {node["statement"]}（{sources(node["at"])}）')
    lines.extend(["", "## 逐条论证关系与原句", ""])
    for edge in candidate["edges"]:
        lines.extend([f'### {edge["from_id"]} → {edge["to_id"]} · {edge["relation"]}', "",
            candidate["nodes"][edge["from_id"]]["statement"], "", candidate["nodes"][edge["to_id"]]["statement"],
            "", edge["reason"], "", *quotes(edge["at"]), ""])
    lines.extend(["## 待解问题", ""])
    for row in candidate["question_states"]:
        lines.append(f'- {row["question_id"]} · {row["state"]} {row["remaining"]}')
    for gap in candidate["gaps"]:
        lines.append(f'- {gap["description"]}（{sources(gap["at"])}）')
    return "\n".join(lines) + "\n"
