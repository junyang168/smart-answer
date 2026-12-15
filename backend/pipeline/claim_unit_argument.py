"""Generate unit-wide argument candidates from source-bound groups and their native Claims."""

from collections import defaultdict, deque
import fcntl
import hashlib
import json
from pathlib import Path
import re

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
        "涉及原文词义、文法或译本辨析时，完整保留教授点名的关键语法特征与所评译本用词，勿泛化省略；讲员点名援引作为依据的经文出处（书卷与章节）须保留在主张或依据里，勿只留结论而略去经文锚点。"
        "不得替教授给语法术语加教科书定义，不得带入讲员未亲口说出的神学或历史百科专名与头衔，也不得自行补写未说过的排他、对比、目的或阐释性半句（如「从而……」「以便……」「表示……」「并非……」）。"
        "逐字稿出现明显语音辨识同音错字或口误时，须对照同段投影片与上下文还原讲员原意，不得把错字当作实质主张；反之，仅出现在投影片而讲员未口述的文法标注或细目，不得并入口述主张。"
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


# Who is speaking: general speaker & stance discipline (de-overfitted from sermon-specific examples).
SPEAKER_RULE = (
    "分清說話人與立場。陳述只寫講員自己的判斷；不是他的話，不寫成他的判斷："
    "念出的經文寫成經文說的，接著的解釋才是他的判斷；明確以「某作者說」轉述聖經作者論述時須保留引述主語，不刪主語寫成講員個人斷言；"
    "聽眾提問／質疑、轉述他人看法、或先代述反方／錯誤內心推論隨即反駁的聲音，須明寫來源或「被反駁的錯誤推論」，絕不寫成講員的主張（Claim），除非他明說同意；"
    "講員談個人自身經歷與做法（「我現在……」「我寧願……」）、禱告中的祈求，或轉述／以第一人稱口吻代述經文中人物或聖經作者對當時特定對象說話時，須保留原說話人、對象與禱告／個人口徑，不可刪去主語改寫成對所有人的普遍通則或「應／要」規範要求，除非他明說推及聽眾；"
    "凡反問嘲諷、誇張反例或明說錯誤／不可能的說法，禁止建為 kind=\"question\" 或中性疑問句，須建為 kind=\"position\" 並明寫為講員駁斥的錯誤說法或誇張誤解，再以 refutes 連向它；"
    "凡講員明確反對或主張改換的用語，禁止在他的主張裡反過來沿用被反對的舊詞；"
    "若講員對經文教導或判斷加了文化處境、歷史對象、條件或讓步前提（如「在當時當地文化下」「若／既然要求」「對特定對象而言」），該主張陳述本身必須保留此限定範圍，不可抽成無條件普遍規律；"
    "講員針對單一經節、特定經文詞句或具體案例所給的讀法與提醒，除非他明言推及所有經文或全體受教者，否則須保留具體經文或對象範圍，不可抽象泛化為普遍讀經通則或全稱受眾規範；"
    "保留原語氣強度與觀察口徑：描述性、容許性或個人經驗觀察陳述不拔高為普遍規範，也不將個人觀察改寫成前文定義推出的結論。"
)


# Separate bare personal criticism / housekeeping / jokes from actual argument premises.
DIGRESSION_RULE = (
    "僅批評對方動機、身份或來歷而未給經文或推理的純評論，不建為論證依據；講員教導的讀經與解經原則屬於有效教導，照常保留。"
    "課程進度安排、場務預告、延後說明或純幽默插曲不是論證，不建 question 或其他節點，也不接入主論證作 supports 或 illustrates。"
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
    "你是讲课记录的论证整理者。输入为同一阅读单元按录音顺序逐句编号的原文、各组已生成的Claim及原先留题的Question。"
    "先从开题追到作答处，再从核心结论倒查承重前提，用有向边还原讲员如何从问题走到判断。"
    "现有C和Q编号直接引用，不重复生成；new_nodes（编号N1、N2…）用于补齐遗漏的证据、承重前提、关键中间步骤、独立插问、例证、反方立场与讲员明确提出但未抽取的主张。"
    "核心原则："
    "1. 保留推理骨架，不压扁、不脑补：假设读者只见节点与边理由，完整保留支撑判断的具体依据、讲员点名援引的佐证经文出处（含投影片所列章节）与核心喻体、限定范围、原文词义／文法／译本辨析、讲员亲口界定的历史／语言专名、明言据以取信的资历／亲身经历凭据，以及连续因果推论链（拆出前提与结论并以supports相连，勿压扁为孤立长句）；"
    "不得替讲员补充未说过的教科书定义、百科专名或排他／对比／目的延伸半句；逐字稿出现明显语音辨识同音错字或口误时，须对照同段投影片与上下文还原讲员原意，不得把错字写进节点；反之，仅出现在投影片而讲员未口述的文法标注或细目，不得并入口述节点；反问强烈否定改写为明确否定句，全称否定勿擅自缩小范围；段末据前文论证提出的严肃规范性警告或归结须抽为独立claim并连上前提。"
    "2. 边必须对应原文真实推论（严禁错接）：每条supports的依据必须确实在原文中用来推出该紧邻目标结论，切勿跳过紧邻结论去错连他段主张，也切勿把口语换气／过渡词或投影片换段当成逻辑支持；"
    "前一段的收尾劝勉或刚结束的举例岔题，切勿跨越段落边界错接为下一段回归主旨或紧邻经文解释的supports前提；"
    "宏观总括句应指向它所总括的核心论点或多条前提；归谬论证中条件推论与现实反例共同以refutes指向被反驳的前提，勿把现实反例连成反驳条件推论本身；同一对节点间不得互指双向supports/illustrates；"
    "例证说清所说明的要点及适用范围，故事中人物行为与讲员教导分开。"
    "3. 显性框架与过渡必须串通：讲员提出的解经方法／阅读原则、多点框架、显性类比、跨章节或跨卷书呼应、以及消除前文困难的解释，须用supports、contextualizes、qualifies或answers连回主线并写清可核对的中文reason；"
    "凡讲员以明确承接词（如「所以」「这就是为什么」「另一个证据」「必须先……才能……」「可是」）连接前后论点、因果桥梁、先决条件或转折对比时，须保留该承接节点并以有向边串通，勿将两段拆成无关的平行结论；"
    "不要留下本有原文承接却0条连边的孤立节点，也不要为连满而强加原文没有的关系。"
    "4. 锚点与格式：只引用输入句号的整数位置（at可列多句）；新claim的at限同一讲，跨讲支持另建边；"
    "attribution区分explicit（讲员明言）、direct_inference（步骤直接推出）、editorial（编辑联系）；所有question均须填question_states（未答保留open），gaps仅列原文仍缺的必要承接，不用外部资料。"
)
# Items he announces and then takes one by one.
ENUMERATION_RULE = (
    "讲员先宣告一组分项框架再依次展开各项时，每一项各自建节点（事例用example，论点用claim），"
    "at列讲该项的句子，并以illustrates或supports连回宣告或总括该组的节点（reason注明次序）；"
    "已有节点直接复用，不在总括句里一笔带过。未宣告成组的顺带提及不按本条拆分。"
)

# What the connection step actually sends; _request_bytes measures the same text.
CONNECTION_PROMPT = GRAPH_PROMPT + SPEAKER_RULE + DIGRESSION_RULE + ENUMERATION_RULE


def check_positions(values, length):
    if (not values or len(set(values)) != len(values)
            or any(type(i) is not int or not 1 <= i <= length for i in values)):
        raise ValueError(f"invalid unit evidence positions: {values}")


def bind_graph(reading, claims, questions, answer, *, check_question_states=True):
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
                raise ValueError(f"an answer must point to a question ({a} -> {b} is {nodes[b]['kind']})")
            if link["attribution"] != "editorial":
                answered.add(b)
    if check_question_states:
        states = answer["question_states"]
        wanted = {key for key, node in nodes.items() if node["kind"] == "question"}
        got = {r["question_id"] for r in states}
        if len(states) != len(wanted) or got != wanted:
            missing = sorted(wanted - got)
            unexpected = sorted(got - wanted)
            raise ValueError(
                f"every unit question needs one disposition "
                f"(missing={missing}, unexpected={unexpected}; only kind='question' IDs belong in question_states)"
            )
        for row in states:
            qid = row["question_id"]
            if (row["state"] != "open") != (qid in answered):
                has_edge = "has" if qid in answered else "lacks"
                raise ValueError(
                    f"question disposition disagrees with source-backed answer edges "
                    f"({qid}: state={row['state']!r} but {has_edge} a non-editorial 'answers' edge)"
                )
            if row["state"] != "answered" and not row["remaining"].strip():
                raise ValueError(f"open/partly_answered question needs its unresolved part ({qid})")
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


ORAL_TRANSITION_RE = re.compile(
    r"^\s*(?:所以呢|你看啊|那我們看|那我们看|接下來|接下来|下面我們看|下面我们看|好[，,、]|那[，,、])"
)
LONG_RANGE_SUPPORT_GAP = 25
BACKWARD_SUPPORT_MARGIN = 3


def _min_position_gap(pos_a, pos_b):
    if not pos_a or not pos_b:
        return 0
    return min(abs(a - b) for a in pos_a for b in pos_b)


def diagnose_graph_structure(reading, nodes, edges):
    """Deterministic structural audit of a unit argument graph before Phase B.

    Checks three concrete structural signals without calling any model:
      1. isolated_nodes: nodes with 0 incident edges.
      2. disconnected_components: >1 undirected connected components, ordered by earliest sentence.
      3. suspicious_edges: bidirectional pairs, backward supports, long-range supports, or
         supports anchored on slide/oral transitions.
    """
    adj = defaultdict(set)
    deg = defaultdict(int)
    directed_non_answer_pairs = set()
    for edge in edges:
        a, b = edge["from_id"], edge["to_id"]
        adj[a].add(b)
        adj[b].add(a)
        deg[a] += 1
        deg[b] += 1
        if edge.get("relation") != "answers":
            directed_non_answer_pairs.add((a, b))

    isolated_nodes = [nid for nid in nodes if deg[nid] == 0]

    visited = set()
    raw_comps = []
    for nid in nodes:
        if nid in visited:
            continue
        q = deque([nid])
        visited.add(nid)
        comp = []
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nxt in adj.get(cur, ()):
                if nxt in nodes and nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        comp.sort(key=lambda x: (min(nodes[x]["at"]), x))
        min_at = min(min(nodes[x]["at"]) for x in comp)
        max_at = max(max(nodes[x]["at"]) for x in comp)
        raw_comps.append((min_at, max_at, comp))

    raw_comps.sort(key=lambda item: (item[0], item[1]))
    components = []
    for idx, (min_at, max_at, comp) in enumerate(raw_comps, 1):
        boundary_ids = list(dict.fromkeys(comp[:2] + comp[-2:]))
        components.append({
            "component_id": f"COMP{idx:02d}",
            "span": [min_at, max_at],
            "node_count": len(comp),
            "node_ids": comp,
            "boundary_nodes": [
                {"id": nid, "kind": nodes[nid]["kind"], "at": nodes[nid]["at"],
                 "statement": nodes[nid]["statement"]}
                for nid in boundary_ids
            ],
        })

    rows = getattr(reading, "sentences", []) or []
    slide_positions = {
        i + 1
        for i, row in enumerate(rows)
        if row.get("native_slide") or row.get("visual_locator")
    }

    suspicious_edges = []
    for idx, edge in enumerate(edges, 1):
        a, b, rel = edge["from_id"], edge["to_id"], edge["relation"]
        if a not in nodes or b not in nodes:
            continue
        reasons = []
        if rel != "answers" and (b, a) in directed_non_answer_pairs:
            reasons.append("bidirectional_pair")
        if rel == "supports":
            from_at = nodes[a]["at"]
            to_at = nodes[b]["at"]
            edge_at = edge.get("at") or []
            lo_end, hi_end = min(max(from_at), max(to_at)), max(min(from_at), min(to_at))
            crosses_slide = any(lo_end < spos < hi_end for spos in slide_positions)
            lands_on_slide = crosses_slide and any(
                any(abs(pos - spos) <= 1 for spos in slide_positions)
                for pos in edge_at
            )
            oral_filler = False
            if edge_at and 1 <= edge_at[0] <= len(rows):
                first_text = rows[edge_at[0] - 1].get("text") or ""
                if ORAL_TRANSITION_RE.search(first_text):
                    oral_filler = True
            if lands_on_slide or oral_filler:
                reasons.append("oral_or_slide_transition_support")
        if reasons:
            suspicious_edges.append({
                "edge_index": idx,
                "from_id": a,
                "to_id": b,
                "relation": rel,
                "at": edge.get("at") or [],
                "reason": edge.get("reason") or "",
                "flags": reasons,
            })

    disconnected_components = components if len(components) > 1 else []
    needs_audit = bool(isolated_nodes or disconnected_components or suspicious_edges)
    return {
        "needs_audit": needs_audit,
        "component_count": len(components),
        "isolated_nodes": isolated_nodes,
        "components": components,
        "disconnected_components": disconnected_components,
        "suspicious_edges": suspicious_edges,
    }


AUDIT_SCHEMA = creation.schema("unit_graph_audit_patch", {
    "add_nodes": creation.array(creation.object_schema({
        "id": TEXT,
        "kind": {"type": "string", "enum": ["evidence", "observation", "example", "position", "question", "claim"]},
        "statement": TEXT,
        "at": POSITIONS,
    })),
    "add_edges": creation.array(creation.object_schema({
        "from_id": TEXT,
        "to_id": TEXT,
        "relation": {"type": "string", "enum": EDGE_TYPES},
        "reason": TEXT,
        "at": POSITIONS,
        "attribution": {"type": "string", "enum": ["explicit", "direct_inference", "editorial"]},
    })),
    "update_edges": creation.array(creation.object_schema({
        "edge_index": {"type": "integer"},
        "from_id": TEXT,
        "to_id": TEXT,
        "relation": {"type": "string", "enum": EDGE_TYPES},
        "reason": TEXT,
        "at": POSITIONS,
        "attribution": {"type": "string", "enum": ["explicit", "direct_inference", "editorial"]},
    })),
    "remove_edge_indices": creation.array({"type": "integer"}),
    "independent_component_ids": creation.array(TEXT),
    "notes": TEXT,
})

AUDIT_PROMPT = (
    "你是讲课论证图的结构体检复核员。程序刚对初始论证图做完确定性结构扫描，圈出了三类疑点：\n"
    "1. isolated_nodes（0 条连边的落单节点）；\n"
    "2. disconnected_components（按原文时间先后排列的多个不连通分量）；\n"
    "3. suspicious_edges（可能存在时间倒指、超远跨段跳接、双向互指，或把口语换气／投影片换段误判为 supports 的边）。\n"
    "请你严格对照提供的原文句子（sentences）只复核这些疑点，给出最小补丁：\n"
    "- 对落单节点与相邻分量：先查原文交界处。若原文确有逻辑承接、问答、对比、跨经文呼应或总括关系，用 add_edges 连回主线（仅在原文确有缺失的承重过渡步时用 add_nodes 补 1 个未用过的 N 编号节点）；若原文确实是独立子题，切勿强连，将其 component_id 写入 independent_component_ids。\n"
    "- 对每条 suspicious_edges：核对原文中 from_id 是否真的用来推出 to_id。若只是口语过渡词（如「所以呢、你看啊」）或投影片换段，用 remove_edge_indices 删除；若跳过了紧邻结论或指错目标，用 update_edges 改接真实端点与 reason；若原文确有该支持关系，保留不动。\n"
    "- 严禁修改未报错的正常节点与边；所有 at 必须是输入 sentences 中存在的 1-based 整数句号；新增 claim 的 at 限同一讲；不得制造双向 supports/illustrates 或自指边。"
) + SPEAKER_RULE


def _apply_audit_patch(reading, claims, questions, answer, patch):
    """Apply minimal post-connect audit patch and validate through bind_graph()."""
    new_nodes = [dict(n) for n in answer["new_nodes"]]
    edges = [dict(e) for e in answer["edges"]]
    question_states = [dict(q) for q in answer["question_states"]]
    gaps = [dict(g) for g in answer["gaps"]]

    existing_ids = set(claims) | set(questions) | {n["id"] for n in new_nodes}
    added_nodes = 0
    for node in patch.get("add_nodes") or []:
        nid = node["id"]
        if nid in existing_ids:
            raise ValueError(f"audit patch add_nodes collided with existing node {nid}")
        new_nodes.append(dict(node))
        existing_ids.add(nid)
        added_nodes += 1

    remove_set = set(patch.get("remove_edge_indices") or [])
    for idx in remove_set:
        if not isinstance(idx, int) or not 1 <= idx <= len(edges):
            raise ValueError(f"audit patch remove_edge_indices out of range: {idx}")

    updates_by_idx = {}
    for upd in patch.get("update_edges") or []:
        idx = upd["edge_index"]
        if not isinstance(idx, int) or not 1 <= idx <= len(edges):
            raise ValueError(f"audit patch update_edges out of range: {idx}")
        if idx in remove_set:
            continue
        updates_by_idx[idx] = {k: v for k, v in upd.items() if k != "edge_index"}

    rebuilt_edges = []
    edge_sigs = set()
    for idx, edge in enumerate(edges, 1):
        if idx in remove_set:
            continue
        cur = updates_by_idx.get(idx, edge)
        sig = (cur["from_id"], cur["to_id"], cur["relation"], cur["reason"].strip(), tuple(sorted(cur["at"])))
        if sig not in edge_sigs:
            edge_sigs.add(sig)
            rebuilt_edges.append(cur)

    added_edges = 0
    for edge in patch.get("add_edges") or []:
        sig = (edge["from_id"], edge["to_id"], edge["relation"], edge["reason"].strip(), tuple(sorted(edge["at"])))
        if sig not in edge_sigs:
            edge_sigs.add(sig)
            rebuilt_edges.append(dict(edge))
            added_edges += 1

    # Reconcile question_states if new questions or new source-backed answers were added/removed
    all_nodes_preview = {cid: {"kind": "claim"} for cid in claims}
    all_nodes_preview.update({qid: {"kind": "question"} for qid in questions})
    for n in new_nodes:
        all_nodes_preview[n["id"]] = n
    answered_qs = {
        e["to_id"]
        for e in rebuilt_edges
        if e["relation"] == "answers"
        and e.get("attribution") != "editorial"
        and all_nodes_preview.get(e["to_id"], {}).get("kind") == "question"
    }
    states_by_qid = {row["question_id"]: dict(row) for row in question_states}
    reconciled_states = []
    for qid, node in all_nodes_preview.items():
        if node.get("kind") != "question":
            continue
        row = states_by_qid.get(qid)
        if qid in answered_qs:
            if row and row["state"] in ("answered", "partly_answered"):
                reconciled_states.append(row)
            else:
                reconciled_states.append({"question_id": qid, "state": "answered", "remaining": ""})
        else:
            remaining = (row.get("remaining") if row else "") or "待后续段落或课程解答"
            reconciled_states.append({"question_id": qid, "state": "open", "remaining": remaining})

    patched_answer = {
        "new_nodes": new_nodes,
        "edges": rebuilt_edges,
        "question_states": reconciled_states,
        "gaps": gaps,
    }
    patched_nodes = bind_graph(reading, claims, questions, patched_answer)
    ops_summary = {
        "added_nodes": added_nodes,
        "added_edges": added_edges,
        "updated_edges": len(updates_by_idx),
        "removed_edges": len(remove_set),
    }
    return patched_answer, patched_nodes, ops_summary


def _build_audit_content(rows, nodes, edges, diag, slides, ports, window=12):
    indexed_edges = [{"edge_index": i, **edge} for i, edge in enumerate(edges, 1)]
    compact_nodes = {
        nid: {"kind": n["kind"], "at": n["at"], "statement": n["statement"]}
        for nid, n in nodes.items()
    }
    base_diag = {
        "isolated_nodes": diag["isolated_nodes"],
        "disconnected_components": [
            {k: v for k, v in c.items() if k != "node_ids"}
            for c in diag["disconnected_components"]
        ],
        "suspicious_edges": diag["suspicious_edges"],
    }
    full_content = {
        "sentences": _encode_sentence_lines(rows, 0, len(rows)),
        "nodes": compact_nodes,
        "edges": indexed_edges,
        "diagnosis": base_diag,
        **slides.for_rows(rows),
    }
    req = dict(
        identity=ports.identity["gpt"],
        system=AUDIT_PROMPT + (SLIDE_INSTRUCTION if full_content.get("slide_images") or full_content.get("slide_markdown") else ""),
        input={"task": "creation_unit_graph_audit", **full_content},
        schema=AUDIT_SCHEMA,
    )
    if len(json.dumps(req, ensure_ascii=False).encode()) <= creation.f.GPT_BYTES - 2048:
        return full_content

    # Scope sentences to neighborhoods around isolated nodes, component boundaries, and suspicious edges.
    seed_positions = set()
    for nid in diag["isolated_nodes"]:
        seed_positions.update(nodes[nid]["at"])
    for comp in diag["disconnected_components"]:
        for bn in comp["boundary_nodes"]:
            seed_positions.update(bn["at"])
    for se in diag["suspicious_edges"]:
        seed_positions.update(se["at"])
        if se["from_id"] in nodes:
            seed_positions.update(nodes[se["from_id"]]["at"])
        if se["to_id"] in nodes:
            seed_positions.update(nodes[se["to_id"]]["at"])

    keep = set()
    for pos in seed_positions:
        for p in range(max(1, pos - window), min(len(rows), pos + window) + 1):
            keep.add(p)
    scoped_lines = []
    previous = None
    for pos in sorted(keep):
        row = rows[pos - 1]
        location = (row["source_id"], row["paragraph"], row["modality"])
        if location != previous:
            scoped_lines.append(list(location))
            previous = location
        text = f"[投影片 {row['visual_locator']}]" if row.get("native_slide") else row["text"]
        scoped_lines.append([pos, text])

    scoped_rows = [rows[p - 1] for p in sorted(keep)]
    return {
        "sentences": scoped_lines,
        "nodes": compact_nodes,
        "edges": indexed_edges,
        "diagnosis": base_diag,
        "scoped_to_findings": True,
        **slides.for_rows(scoped_rows),
    }


def post_connect_graph_audit(root, context, claims, questions, answer, nodes, ports, slides):
    """Run deterministic structural diagnosis and at most 1 bounded audit pass when flagged."""
    before_diag = diagnose_graph_structure(context.reading, nodes, answer["edges"])
    report = {
        "audit_called": False,
        "before": {
            "component_count": before_diag["component_count"],
            "isolated_nodes": before_diag["isolated_nodes"],
            "suspicious_edge_count": len(before_diag["suspicious_edges"]),
            "suspicious_edges": before_diag["suspicious_edges"],
        },
        "ops_summary": {"added_nodes": 0, "added_edges": 0, "updated_edges": 0, "removed_edges": 0},
        "independent_component_ids": [],
        "notes": "",
        "patch_error": None,
    }
    if not before_diag["needs_audit"]:
        report["after"] = report["before"]
        artifacts.save(root / "graph-audit-report.json", report)
        return answer, nodes, report

    audit_content = _build_audit_content(
        context.reading.sentences, nodes, answer["edges"], before_diag, slides, ports
    )
    report["audit_called"] = True
    try:
        patch = slides.call(
            root / "connections-audit",
            ports,
            "creation_unit_graph_audit",
            audit_content,
            AUDIT_SCHEMA,
            AUDIT_PROMPT,
            context.reading.verify,
        )
        patched_answer, patched_nodes, ops_summary = _apply_audit_patch(
            context.reading, claims, questions, answer, patch
        )
        after_diag = diagnose_graph_structure(context.reading, patched_nodes, patched_answer["edges"])
        report["ops_summary"] = ops_summary
        report["independent_component_ids"] = list(patch.get("independent_component_ids") or [])
        report["notes"] = str(patch.get("notes") or "")
        report["after"] = {
            "component_count": after_diag["component_count"],
            "isolated_nodes": after_diag["isolated_nodes"],
            "suspicious_edge_count": len(after_diag["suspicious_edges"]),
            "suspicious_edges": after_diag["suspicious_edges"],
        }
        artifacts.save(root / "graph-audit-report.json", report)
        return patched_answer, patched_nodes, report
    except Exception as exc:
        # Fail-safe: never corrupt a valid initial graph if the audit patch fails validation.
        report["patch_error"] = str(exc)
        report["after"] = report["before"]
        artifacts.save(root / "graph-audit-report.json", report)
        return answer, nodes, report


def connect(root, context, claims, ports, slides=None, *, enable_graph_audit=True):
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
        for retry_idx in (1, 2):
            try:
                nodes = bind_graph(context.reading, claims, questions, answer)
                break
            except ValueError as exc:
                retry_content = {**full_content, "previous_validation_error": str(exc)}
                if _request_bytes(ports, retry_content) > creation.f.GPT_BYTES:
                    raise
                answer = slides.call(root / f"connections-retry-{retry_idx:02d}", ports, "creation_unit_connections",
                                       retry_content, GRAPH, CONNECTION_PROMPT, context.reading.verify)
        else:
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
            cur_content = batch_content(end)
            part = slides.call(root / f"connections-{batch:02d}", ports, "creation_unit_connections",
                                 cur_content, GRAPH, CONNECTION_PROMPT, context.reading.verify)
            is_final_batch = (end == len(rows))
            for retry_idx in (1, 2, 3):
                try:
                    trial_nodes = dict(merged_nodes)
                    trial_edges = list(merged_edges)
                    trial_sigs = set(edge_sigs)
                    trial_states = dict(merged_states)
                    trial_gaps = list(merged_gaps)
                    for node in part["new_nodes"]:
                        nid = node["id"]
                        if nid in claims or nid in questions:
                            raise ValueError(f"unit connections batch {batch} collided with fixed node {nid}")
                        if nid in trial_nodes:
                            prev = trial_nodes[nid]
                            if (prev.get("kind"), prev.get("statement"), sorted(prev.get("at") or ())) != (
                                node.get("kind"), node.get("statement"), sorted(node.get("at") or ())
                            ):
                                raise ValueError(f"unit connections batch {batch} redefined existing node {nid}")
                        else:
                            trial_nodes[nid] = node
                    for link in part["edges"]:
                        sig = (link["from_id"], link["to_id"], link["relation"],
                               link["reason"].strip(), tuple(sorted(link["at"])))
                        if sig not in trial_sigs:
                            trial_sigs.add(sig)
                            trial_edges.append(link)
                    for row in part["question_states"]:
                        trial_states[row["question_id"]] = row
                    trial_gaps.extend(part["gaps"])
                    trial_answer = {
                        "new_nodes": list(trial_nodes.values()),
                        "edges": trial_edges,
                        "question_states": list(trial_states.values()),
                        "gaps": trial_gaps,
                    }
                    nodes = bind_graph(context.reading, claims, questions, trial_answer,
                                       check_question_states=is_final_batch)
                    merged_nodes, merged_edges, edge_sigs, merged_states, merged_gaps = (
                        trial_nodes, trial_edges, trial_sigs, trial_states, trial_gaps
                    )
                    answer = trial_answer
                    break
                except ValueError as exc:
                    if retry_idx == 3:
                        raise
                    retry_end = end
                    retry_content = {**batch_content(retry_end), "previous_validation_error": str(exc)}
                    while _request_bytes(ports, retry_content) > creation.f.GPT_BYTES and retry_end > start + 1:
                        retry_end -= 1
                        retry_content = {**batch_content(retry_end), "previous_validation_error": str(exc)}
                    if _request_bytes(ports, retry_content) > creation.f.GPT_BYTES:
                        raise
                    end = retry_end
                    is_final_batch = (end == len(rows))
                    part = slides.call(root / f"connections-{batch:02d}-retry-{retry_idx:02d}", ports,
                                       "creation_unit_connections", retry_content, GRAPH,
                                       CONNECTION_PROMPT, context.reading.verify)
            start = end
    if enable_graph_audit:
        answer, nodes, _ = post_connect_graph_audit(
            root, context, claims, questions, answer, nodes, ports, slides
        )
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
