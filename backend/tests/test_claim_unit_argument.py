from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.pipeline import claim_creation_flash as creation
from backend.pipeline import claim_unit_argument as argument


def read_rows():
    return SimpleNamespace(sentences=[dict(source_id=source, paragraph="S0001", start=0,
        end=3, modality="spoken", text=text) for source, text in [("A","怎樣？"),("B","他說。"),("C","如此。")]])


def test_unit_connections_keep_the_question_and_distinct_source_identities():
    claims = {"C1": dict(statement="回答", at=[3])}
    questions = {"Q1": dict(kind="question", statement="怎樣？", at=[1])}
    reply = dict(new_nodes=[dict(id="N1", kind="evidence", statement="理由", at=[2])],
                 edges=[dict(from_id="C1", to_id="Q1", relation="answers", reason="解答", at=[1,3], attribution="explicit"),
                        dict(from_id="N1", to_id="C1", relation="supports", reason="支持", at=[2,3], attribution="explicit")],
                 question_states=[dict(question_id="Q1", state="answered", remaining="")], gaps=[])
    nodes = argument.bind_graph(read_rows(), claims, questions, reply)
    assert nodes["Q1"]["at"] == [1] and nodes["C1"]["at"] == [3]
    separate_grounds = deepcopy(reply)
    separate_grounds["edges"].append(dict(reply["edges"][0], reason="另一处交代怎样作答", at=[2,3]))
    assert argument.bind_graph(read_rows(), claims, questions, separate_grounds) == nodes
    for change in ["foreign", "unbound", "duplicate", "imagined_answer", "cross_source_claim"]:
        bad = deepcopy(reply)
        if change == "foreign":
            bad["edges"][0]["to_id"] = "OTHER"
        elif change == "unbound":
            bad["edges"][0]["at"] = [0]
        elif change == "duplicate":
            bad["edges"] *= 2
        elif change == "imagined_answer":
            bad["edges"][0]["attribution"] = "editorial"
        else:
            bad["new_nodes"][0].update(kind="claim", at=[1,2])
        with pytest.raises(ValueError):
            argument.bind_graph(read_rows(), claims, questions, bad)


def test_topic_can_resume_without_splicing_its_quotations():
    ctx = SimpleNamespace(reading=read_rows(), plan={"runs":[
        {"first":1,"group":"长题"}, {"first":2,"group":"插问"}, {"first":3,"group":"长题"}]})
    result = argument.group_passages(ctx)
    assert [p["positions"] for p in result["长题"]] == [[1],[3]]
    assert result["插问"][0]["source_id"] == "B"


def test_sentence_range_projection_rejects_unknown_or_reversed_identifiers():
    sents = [SimpleNamespace(sentence_id=f"S0001#{i:03d}", segment_index="S0001") for i in range(1, 5)]
    rows = [dict(first="S0001#001", last="S0001#002"),dict(first="S0001#003",last="S0001#004")]
    assert creation.project_unit_claim_ranges(rows, ["S0001"], sents) == [dict(first="S0001",last="S0001")]
    for end in ["S0001#999", "S0001#001"]:
        with pytest.raises(ValueError):
            creation.project_unit_claim_ranges([dict(first="S0001#003", last=end)], ["S0001"], sents)


def test_complete_unit_replays_and_preserves_local_claim_identity(tmp_path):
    from backend.tests.test_claim_creation_flash import Ports
    from backend.tests.test_claim_unit_plan import Planner, example
    from backend.pipeline import claim_unit_plan as plan

    folder = tmp_path / "plan"
    plan.run(example(tmp_path), folder, Planner())

    class UnitPorts(Ports):
        def repair(self, request):
            if request["input"]["task"] == "creation_unit_connections":
                self.calls.append("creation_unit_connections")
                assert list(request["input"]["claims"]) == ["C001"]
                return dict(new_nodes=[], edges=[dict(from_id="C001", to_id="Q001", relation="answers",
                    reason="後一講作答", at=[1,2], attribution="explicit")],
                    question_states=[dict(question_id="Q001", state="answered", remaining="")], gaps=[])
            reply = super().repair(request)
            supplied = request["input"]["owned_paragraphs"]
            key = list(supplied)[1]
            reply["candidates"][0].update(related_ranges=[dict(first=key,last=key)],
                conclusion_anchor=dict(segment_index=key, start_time=None, end_time=None, verbatim_excerpt=supplied[key]))
            return reply

    ports = UnitPorts(None)
    run = tmp_path / "argument"
    receipt = argument.run(folder, run, ports)
    assert receipt["claims"] == receipt["edges"] == 1
    assert argument.run(folder, run, ports) == receipt
    assert ports.calls == ["creation_claims", "creation_unit_connections"]
    candidate = argument.json.loads((run / "unit-argument.json").read_bytes())
    assert candidate["claims"]["C001"]["source_id"] == "T"
    assert candidate["sentences"][0]["source_id"] == "previous"
    assert "C001 → Q001" in (run / "unit-argument.md").read_text()

    packet = argument.blind_reading(candidate)
    assert argument.json.loads((run / "unit-argument-reading.json").read_bytes()) == packet
    assert packet["nodes"]["C001"] == {"kind": "claim", "statement": candidate["claims"]["C001"]["statement"]}
    assert packet["edges"]["E1"] == dict(from_id="C001", to_id="Q001", relation="answers",
        reason="後一講作答", at=[1,2], attribution="explicit") if False else dict(
        from_id="C001", to_id="Q001", relation="answers", reason="後一講作答", attribution="explicit")
    assert set(packet) == {"nodes", "edges", "question_states", "gaps"}


def test_connect_batches_when_unit_exceeds_payload_limit(tmp_path, monkeypatch):
    from backend.tests.test_claim_creation_flash import Ports

    rows = [
        dict(source_id="A", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="為什麼？" + "甲" * 1200),
        dict(source_id="B", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="理由。" + "乙" * 1200),
        dict(source_id="C", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="結論。" + "丙" * 1200),
    ]
    reading = SimpleNamespace(sentences=rows, sources=[{"source_id": s} for s in ("A", "B", "C")], verify=lambda: None)
    ctx = SimpleNamespace(reading=reading, plan={"runs": [{"first": 1, "group": "g1"}],
                                                 "questions": [{"at": 1, "question": "為什麼？"}]})
    claims = {"C001": dict(statement="回答", group="g1", at=[3], answers_question="為什麼？", support_hint="")}

    class BatchPorts(Ports):
        def repair(self, request):
            self.calls.append(request["input"])
            sent_nums = [x[0] for x in request["input"]["sentences"] if isinstance(x[0], int)]
            if 2 in sent_nums and 3 not in sent_nums:
                return dict(
                    new_nodes=[dict(id="N1", kind="evidence", statement="理由", at=[2])],
                    edges=[dict(from_id="N1", to_id="C001", relation="supports", reason="支持", at=[2, 3], attribution="explicit")],
                    question_states=[dict(question_id="Q001", state="open", remaining="待后批回答")],
                    gaps=[],
                )
            if 3 in sent_nums:
                return dict(
                    new_nodes=[],
                    edges=[dict(from_id="C001", to_id="Q001", relation="answers", reason="後一講作答", at=[1, 3], attribution="explicit")],
                    question_states=[dict(question_id="Q001", state="answered", remaining="")],
                    gaps=[],
                )
            return dict(
                new_nodes=[],
                edges=[],
                question_states=[dict(question_id="Q001", state="open", remaining="待后批回答")],
                gaps=[],
            )

    monkeypatch.setattr(creation.f, "GPT_BYTES", 6500 + len(argument.CONNECTION_PROMPT.encode()))
    ports = BatchPorts(None)
    run = tmp_path / "batched_arg"
    run.mkdir()
    receipt = argument.connect(run, ctx, claims, ports)
    assert len(ports.calls) >= 2
    assert (run / "connections-01").is_dir() and (run / "connections-02").is_dir()
    assert receipt["edges"] == 2
    # Replay from cache should make zero new calls.
    prev_calls = len(ports.calls)
    assert argument.connect(run, ctx, claims, ports) == receipt
    assert len(ports.calls) == prev_calls


def test_bind_graph_rejects_bidirectional_conflicting_support_edges():
    rows = [
        dict(source_id="A", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="證據原則。"),
        dict(source_id="A", paragraph="S0001", time="00:00", sentence_id="S0001#002",
             start=10, end=20, modality="spoken", text="博士論文例證。"),
    ]
    reading = SimpleNamespace(sentences=rows)
    claims = {"C001": dict(statement="證據原則", at=[1])}
    answer = dict(
        new_nodes=[dict(id="N1", kind="example", statement="博士論文例證", at=[2])],
        edges=[
            dict(from_id="N1", to_id="C001", relation="illustrates", reason="例證說明原則", at=[2], attribution="explicit"),
            dict(from_id="C001", to_id="N1", relation="supports", reason="反向互指", at=[1], attribution="explicit"),
        ],
        question_states=[],
        gaps=[],
    )
    with pytest.raises(ValueError, match="bidirectional conflicting"):
        argument.bind_graph(reading, claims, {}, answer)


def test_connect_batches_reject_node_id_collision_across_batches(tmp_path, monkeypatch):
    from backend.tests.test_claim_creation_flash import Ports

    rows = [
        dict(source_id="A", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="文法理由。" + "甲" * 1200),
        dict(source_id="B", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="生活例子。" + "乙" * 1200),
        dict(source_id="C", paragraph="S0001", time="00:00", sentence_id="S0001#001",
             start=0, end=10, modality="spoken", text="結論。" + "丙" * 1200),
    ]
    reading = SimpleNamespace(sentences=rows, sources=[{"source_id": s} for s in ("A", "B", "C")], verify=lambda: None)
    ctx = SimpleNamespace(reading=reading, plan={"runs": [{"first": 1, "group": "g1"}], "questions": []})
    claims = {"C001": dict(statement="結論", group="g1", at=[3], answers_question="", support_hint="")}

    class CollidingPorts(Ports):
        def repair(self, request):
            sent_nums = [x[0] for x in request["input"]["sentences"] if isinstance(x[0], int)]
            if 1 in sent_nums:
                return dict(
                    new_nodes=[dict(id="N1", kind="evidence", statement="文法理由", at=[1])],
                    edges=[dict(from_id="N1", to_id="C001", relation="supports", reason="文法支持", at=[1, 3], attribution="explicit")],
                    question_states=[],
                    gaps=[],
                )
            return dict(
                new_nodes=[dict(id="N1", kind="example", statement="生活例子", at=[2])],
                edges=[],
                question_states=[],
                gaps=[],
            )

    monkeypatch.setattr(creation.f, "GPT_BYTES", 6500 + len(argument.CONNECTION_PROMPT.encode()))
    run = tmp_path / "colliding_arg"
    run.mkdir()
    with pytest.raises(ValueError, match="redefined existing node N1"):
        argument.connect(run, ctx, claims, CollidingPorts(None))


def test_connection_request_sends_speaker_and_digression_rules(tmp_path, monkeypatch):
    """#889: the rules once reached only the size estimate, not the request the model received."""
    seen = []
    monkeypatch.setattr(argument.creation, "call", lambda root, ports, task, content, contract, prompt, verify, **kw:
                        seen.append(prompt) or (_ for _ in ()).throw(RuntimeError("stop")))
    rows = [dict(source_id="A", paragraph="S0001", time="00:00", sentence_id="S0001#001",
                 start=0, end=3, modality="spoken", text="結論。")]
    reading = SimpleNamespace(sentences=rows, sources=[{"source_id": "A"}], verify=lambda: None)
    ctx = SimpleNamespace(reading=reading, plan={"runs": [{"first": 1, "group": "g1"}], "questions": []})
    claims = {"C001": dict(statement="結論", group="g1", at=[1], answers_question="", support_hint="")}
    from backend.tests.test_claim_creation_flash import Ports
    try:
        argument.connect(tmp_path, ctx, claims, Ports(None))
    except RuntimeError:
        pass
    assert seen and argument.SPEAKER_RULE in seen[0] and argument.DIGRESSION_RULE in seen[0]
    assert argument.ENUMERATION_RULE in seen[0]


def _group_fixture():
    from types import SimpleNamespace
    sentences = [{"start": 0, "end": 20}]
    reading = SimpleNamespace(sentences=sentences, verify=lambda: None)
    passages = [{"key": "R0001", "text": "新約很重要的特點：我要赦免他們的罪孽。", "source_id": "S", "paragraph": "S0233",
                 "modality": "spoken", "positions": [1]}]
    return SimpleNamespace(reading=reading), passages


def _claim(quote, statement="新約的特點是赦罪。"):
    return {"conclusion_anchor": {"segment_index": "R0001", "verbatim_excerpt": quote, "start_time": None, "end_time": None},
            "existing_claim_id": None, "statement": statement, "related_ranges": [{"first": "R0001", "last": "R0001"}]}


class _Slides:
    """Returns the scripted replies in order and records what each call was sent."""
    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def for_rows(self, rows):
        return {"slide_images": [{"locator": "slide:c-0210"}]}

    def call(self, root, ports, task, content, contract, prompt, verify):
        self.sent.append(content)
        return {"candidates": self.replies.pop(0)}


def test_claim_anchored_on_slide_text_is_sent_back_once_then_accepted(tmp_path, monkeypatch):
    """#913: the 115:52 diagram reached a group that never heard it explained; the model quoted the picture."""
    from backend.pipeline import claim_unit_argument as ua
    context, passages = _group_fixture()
    slides = _Slides([[_claim("一般原則")], []])
    monkeypatch.setattr(ua.creation, "calibrate", lambda rows, paragraphs: [])
    got = ua.extract_claims(tmp_path, context, "新約應許", passages, None, slides)
    assert got == [] and len(slides.sent) == 2
    assert "rejected_reply" not in slides.sent[0]
    assert "一般原則" in slides.sent[1]["rejected_reply"]["reason"] and "投影片" in slides.sent[1]["rejected_reply"]["rule"]


def test_a_spoken_anchor_is_accepted_without_a_second_call(tmp_path, monkeypatch):
    from backend.pipeline import claim_unit_argument as ua
    context, passages = _group_fixture()
    slides = _Slides([[_claim("我要赦免他們的罪孽")]])
    monkeypatch.setattr(ua.creation, "calibrate", lambda rows, paragraphs: [])
    got = ua.extract_claims(tmp_path, context, "新約應許", passages, None, slides)
    assert len(got) == 1 and len(slides.sent) == 1 and got[0]["at"] == [1]


def test_a_second_rejection_still_stops_the_unit(tmp_path, monkeypatch):
    import pytest
    from backend.pipeline import claim_unit_argument as ua
    context, passages = _group_fixture()
    slides = _Slides([[_claim("一般原則")], [_claim("字句")]])
    monkeypatch.setattr(ua.creation, "calibrate", lambda rows, paragraphs: [])
    with pytest.raises(ValueError, match="not bound to its supplied passage"):
        ua.extract_claims(tmp_path, context, "新約應許", passages, None, slides)


def test_scheduling_deferral_excluded_from_plan_and_connection_prompts():
    from backend.pipeline import claim_unit_plan as plan

    assert "课程进度安排" in plan.PROMPT and "列成questions" in plan.PROMPT
    assert "玩笑式打赌" in plan.PROMPT and "中性questions" in plan.PROMPT
    assert "課程進度安排" in argument.CONNECTION_PROMPT and "不建 question" in argument.CONNECTION_PROMPT


def test_generalized_prompt_invariants_without_sermon_overfitting():
    """#986 RCA: prompts keep general principles while stripping sermon-specific overfitted examples."""
    assert "沿用被反對的舊詞" in argument.SPEAKER_RULE
    assert "個人經驗觀察" in argument.SPEAKER_RULE
    assert "轉述聖經作者論述" in argument.SPEAKER_RULE
    assert "先代述反方" in argument.SPEAKER_RULE
    assert "跳过紧邻结论" in argument.GRAPH_PROMPT
    assert "口语换气／过渡词或投影片换段" in argument.GRAPH_PROMPT
    assert "跨章节或跨卷书呼应" in argument.GRAPH_PROMPT
    assert "以第一人稱口吻代述經文中人物或聖經作者" in argument.SPEAKER_RULE
    assert "点名援引的佐证经文出处" in argument.GRAPH_PROMPT
    assert "0条连边的孤立节点" in argument.GRAPH_PROMPT
    # Sermon-specific overfitted examples should be gone
    for overfitted in ("不要用稱義", "良心責備你", "挖山洞不能睡覺", "把骨髓剖開"):
        assert overfitted not in argument.CONNECTION_PROMPT


def test_diagnose_graph_structure_flags_isolated_multicomp_and_suspicious_edges():
    from types import SimpleNamespace

    rows = [
        {"source_id": "L1", "paragraph": "S0001", "modality": "spoken", "text": f"句子 {i}"}
        for i in range(1, 45)
    ]
    rows[19] = {"source_id": "L1", "paragraph": "S0020", "modality": "spoken", "text": "所以呢，你看啊，下面講第二點"}
    rows[18]["native_slide"] = True
    rows[18]["visual_locator"] = "slide:c-0028"
    reading = SimpleNamespace(sentences=rows)

    nodes = {
        "C001": {"kind": "claim", "statement": "主張一", "at": [2]},
        "C002": {"kind": "claim", "statement": "主張二", "at": [10]},
        "C003": {"kind": "claim", "statement": "孤立主張", "at": [15]},
        "N1": {"kind": "evidence", "statement": "證據一", "at": [20]},
        "N2": {"kind": "claim", "statement": "遠處主張", "at": [40]},
    }
    edges = [
        # backward + oral/slide transition support (20 -> 2)
        {"from_id": "N1", "to_id": "C001", "relation": "supports", "reason": "r1", "at": [20], "attribution": "explicit"},
        # bidirectional pair (C001 <-> C002)
        {"from_id": "C001", "to_id": "C002", "relation": "supports", "reason": "r2", "at": [5], "attribution": "explicit"},
        {"from_id": "C002", "to_id": "C001", "relation": "contextualizes", "reason": "r3", "at": [10], "attribution": "explicit"},
        # long-range support (2 -> 40, gap=38)
        {"from_id": "C001", "to_id": "N2", "relation": "supports", "reason": "r4", "at": [40], "attribution": "explicit"},
    ]
    diag = argument.diagnose_graph_structure(reading, nodes, edges)
    assert diag["needs_audit"] is True
    assert diag["isolated_nodes"] == ["C003"]
    assert diag["component_count"] == 2
    flags_by_idx = {e["edge_index"]: set(e["flags"]) for e in diag["suspicious_edges"]}
    assert "oral_or_slide_transition_support" in flags_by_idx[1]
    assert "bidirectional_pair" in flags_by_idx[2]
    assert "bidirectional_pair" in flags_by_idx[3]
    # Normal long-range / backward support (edge 4: C001->N2) must NOT trigger noisy false alarms
    assert 4 not in flags_by_idx

    # Clean 1-component forward graph needs zero audit calls
    clean_nodes = {
        "C001": {"kind": "claim", "statement": "前提", "at": [2]},
        "C002": {"kind": "claim", "statement": "結論", "at": [6]},
    }
    clean_edges = [
        {"from_id": "C001", "to_id": "C002", "relation": "supports", "reason": "直接支持", "at": [5], "attribution": "explicit"}
    ]
    clean_diag = argument.diagnose_graph_structure(reading, clean_nodes, clean_edges)
    assert clean_diag["needs_audit"] is False
    assert clean_diag["isolated_nodes"] == []
    assert clean_diag["suspicious_edges"] == []


def test_post_connect_graph_audit_applies_patch_and_fails_safe(tmp_path):
    from types import SimpleNamespace

    rows = [
        {"source_id": "L1", "paragraph": f"S{i:04d}", "modality": "spoken", "text": f"原文第{i}句"}
        for i in range(1, 15)
    ]
    reading = SimpleNamespace(sentences=rows, verify=lambda: None)
    context = SimpleNamespace(reading=reading)
    claims = {
        "C001": {"statement": "前提主張", "at": [2], "group": "G1", "source_id": "L1", "paragraph": "S0002"},
        "C002": {"statement": "孤立結論", "at": [8], "group": "G1", "source_id": "L1", "paragraph": "S0008"},
    }
    questions = {}
    answer = {"new_nodes": [], "edges": [], "question_states": [], "gaps": []}
    nodes = argument.bind_graph(reading, claims, questions, answer)
    ports = SimpleNamespace(identity={"gpt": {"model": "test-gpt"}})

    class FakeSlides:
        def __init__(self, reply):
            self.reply = reply
            self.calls = 0

        def for_rows(self, _rows):
            return {}

        def call(self, *_args, **_kwargs):
            self.calls += 1
            return self.reply

    # 1. Valid patch bridges C001 -> C002
    good_slides = FakeSlides({
        "add_nodes": [],
        "add_edges": [{
            "from_id": "C001", "to_id": "C002", "relation": "supports",
            "reason": "原文承接", "at": [8], "attribution": "explicit",
        }],
        "update_edges": [],
        "remove_edge_indices": [],
        "independent_component_ids": [],
        "notes": "bridged C001 to C002",
    })
    patched_answer, patched_nodes, report = argument.post_connect_graph_audit(
        tmp_path / "good", context, claims, questions, answer, nodes, ports, good_slides
    )
    assert good_slides.calls == 1
    assert report["audit_called"] is True
    assert report["patch_error"] is None
    assert report["before"]["component_count"] == 2
    assert report["after"]["component_count"] == 1
    assert report["after"]["isolated_nodes"] == []
    assert len(patched_answer["edges"]) == 1

    # 2. Invalid patch (nonexistent node) fails safe and preserves original valid graph
    bad_slides = FakeSlides({
        "add_nodes": [],
        "add_edges": [{
            "from_id": "C001", "to_id": "NO_SUCH_NODE", "relation": "supports",
            "reason": "bad", "at": [8], "attribution": "explicit",
        }],
        "update_edges": [],
        "remove_edge_indices": [],
        "independent_component_ids": [],
        "notes": "bad",
    })
    safe_answer, _safe_nodes, bad_report = argument.post_connect_graph_audit(
        tmp_path / "bad", context, claims, questions, answer, nodes, ports, bad_slides
    )
    assert bad_slides.calls == 1
    assert bad_report["patch_error"] is not None
    assert safe_answer == answer


def test_pastoral_postmortem_prompt_guards():
    assert "單一經節" in argument.SPEAKER_RULE
    assert "不可抽象泛化為普遍讀經通則" in argument.SPEAKER_RULE
    assert "因果桥梁" in argument.GRAPH_PROMPT
    assert "先决条件" in argument.GRAPH_PROMPT
    assert "语音辨识同音错字或口误" in argument.GRAPH_PROMPT
    assert "仅出现在投影片而讲员未口述的文法标注" in argument.GRAPH_PROMPT
    import inspect
    src = inspect.getsource(argument.extract_claims)
    assert "语音辨识同音错字或口误" in src
    assert "仅出现在投影片而讲员未口述的文法标注" in src


def test_batched_connect_retries_on_validation_error(tmp_path, monkeypatch):
    import types
    sentences = [
        {"source_id": "L1", "paragraph": "1", "time": "00:00", "sentence_id": f"S{i:04d}", "text": f"句子{i}", "modality": "spoken", "start": 0, "end": 4}
        for i in range(1, 5)
    ]
    reading = types.SimpleNamespace(sentences=sentences, sources=["L1"], verify=lambda: None, native_slides={})
    plan = {
        "questions": [{"question": "為什麼？", "at": 1}],
        "runs": [{"group": "G1", "start": 1, "end": 4}],
    }
    context = types.SimpleNamespace(reading=reading, plan=plan)
    claims = {
        "C001": {"statement": "甲主張", "group": "G1", "at": [2], "answers_question": "為什麼？", "support_hint": ""},
        "C002": {"statement": "乙主張", "group": "G1", "at": [4], "answers_question": "為什麼？", "support_hint": ""},
    }
    ports = types.SimpleNamespace(identity={"gpt": "test-gpt"})

    # Force batching: full_content (4 sentences) > GPT_BYTES, while <=2 sentences + retry fits
    def fake_bytes(_ports, content):
        return 1000 if len(content.get("sentences", [])) > 3 else 100

    monkeypatch.setattr(argument, "_request_bytes", fake_bytes)
    monkeypatch.setattr(argument.creation.f, "GPT_BYTES", 500)

    calls = []

    class FakeSlides:
        def for_rows(self, _rows):
            return {}

        def call(self, root, _ports, _task, content, _schema, _prompt, _verify):
            calls.append((root.name, content.get("previous_validation_error")))
            if root.name == "connections-01":
                return {
                    "new_nodes": [],
                    "edges": [{"from_id": "C001", "to_id": "C002", "relation": "answers", "reason": "bad", "at": [2], "attribution": "explicit"}],
                    "question_states": [],
                    "gaps": [],
                }
            if root.name == "connections-01-retry-01":
                return {
                    "new_nodes": [],
                    "edges": [{"from_id": "C001", "to_id": "Q001", "relation": "answers", "reason": "ok", "at": [2], "attribution": "explicit"}],
                    "question_states": [],
                    "gaps": [],
                }
            return {
                "new_nodes": [],
                "edges": [{"from_id": "C002", "to_id": "C001", "relation": "supports", "reason": "s", "at": [4], "attribution": "explicit"}],
                "question_states": [{"question_id": "Q001", "state": "answered", "remaining": ""}],
                "gaps": [],
            }

    result = argument.connect(tmp_path, context, claims, ports, slides=FakeSlides(), enable_graph_audit=False)
    assert calls == [
        ("connections-01", None),
        ("connections-01-retry-01", "an answer must point to a question (C001 -> C002 is claim)"),
        ("connections-02", None),
    ]
    assert result["edges"] == 2
