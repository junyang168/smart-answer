from copy import deepcopy

import pytest

from backend.pipeline.scripture_study_entries import compile_passage, extract_entries


def material():
    lines = ['引文', '結論', '另一個問題', '所以', '結論']
    sentences = [dict(source_id='講一', sentence_id=str(i), text=t) for i, t in enumerate(lines, 1)]
    graph = dict(change_set_id='rev', nodes={'C1': {'at': [3]}}, sentences=sentences, edges=[])
    entry = dict(id='e', section='part', title='第二個問題', intro='', nodes=['C1'],
                 verses=[17, 18], positions=[3, 5], extension_of='')
    selection = dict(book='MAT', chapter=5, unit_revision='rev', audio_passage='mat-5', first_verse=17, last_verse=18,
                     entries=[entry], index_version='v')
    audio = dict(passage='mat-5', resume_version='v', sections=[dict(passage='part', label='3.1 律法',
                 sermons=[dict(transcript_id='講一', source_id='r1', media_url='/one',
                               stretches=[dict(start=0, end=10)], transcript=[
                                   dict(at=i, end=i+1, text=t) for i,t in enumerate(lines)])])])
    return selection, graph, audio, {'17':'經文一','18':'經文二'}


def test_replay_uses_position_and_neighbors_for_repeated_conclusion():
    args = material()
    output = compile_passage(*args)
    row, = output['entries']
    assert (row['at'], row['end'], row['sentence_ids'], row['recording']) == (2,5,['3','5'],'r1')
    assert compile_passage(output, *args[1:]) == output


@pytest.mark.parametrize('defect', ['wrong_recording','drift','wrong_node','gap','ambiguous','wrong_parent'])
def test_bad_bindings_do_not_produce_playback_links(defect):
    selection, graph, audio, verses = material()
    recording = audio['sections'][0]['sermons'][0]
    if defect == 'wrong_recording':
        recording['transcript_id'] = '講二'
    elif defect == 'drift':
        audio['resume_version'] = 'changed'
    elif defect == 'wrong_node':
        graph['nodes']['C1']['at'] = [1]
    elif defect == 'gap':
        graph['nodes']['C1']['at'] = [4]  # Its only evidence falls in the omitted audio.
        recording['stretches'] = [dict(start=0,end=3),dict(start=4,end=10)]
    elif defect == 'ambiguous':
        recording['transcript'] += deepcopy(recording['transcript'])
    else:
        selection['entries'][0]['extension_of'] = 'absent'
    with pytest.raises(ValueError):
        compile_passage(selection, graph, audio, verses)


def test_blind_extraction_only_supplies_source_material():
    import json
    spec, graph, audio, verses = material()
    class Replay:
        model = 'fixture'
        def generate_json(self, system, prompt, schema):
            packet = json.loads(prompt)
            assert 'entries' not in packet and '第二個問題' not in prompt
            assert packet['sections'][0]['recordings'][0]['source'] == '講一'
            return {'entries': spec['entries']}
    selection = extract_entries(spec, graph, audio, verses, Replay())
    assert compile_passage(selection, graph, audio, verses)['entries'][0]['at'] == 2


def test_deck_and_listening_hierarchy_reach_model_and_bound_output():
    import json

    spec, graph, audio, verses = material()
    run = audio['sections'][0]
    run.update(unit_id='3', unit_label='律法', unit_passage='mat-5-17-18',
               sub_unit_id='3.1', continued=True)
    recording = run['sermons'][0]
    slide = dict(at=1.5, seconds=3, title='對讀兩約', points=[{'at': 3, 'text': '共同的要求'}],
                 verses=['mat-5-17'], scriptures=[{'at': 2, 'scripture': 'rom-8-4'}],
                 diagram={'title':'兩律法','kind':'professor','origin':'另一講','sha256':'a'*64,
                          'image_src':'asset-bytes'})
    recording['slides'] = [slide, dict(at=5, seconds=1, title='下一題')]
    sibling = dict(run, passage='intro', sub_unit_id='3.0', continued=False, sermons=[])
    audio['sections'].insert(0, sibling)

    class Replay:
        model = 'fixture'
        def generate_json(self, system, prompt, schema):
            outline = json.loads(prompt)['sections']
            assert [s['sub_unit_id'] for s in outline] == ['3.0','3.1']
            assert outline[1]['continued'] and outline[1]['unit_label'] == '律法'
            first_page = outline[1]['recordings'][0]['slides'][0]
            assert first_page['matched_positions'] == [3,4]
            assert first_page['points'] == slide['points']
            assert first_page['verses'] == slide['verses']
            assert first_page['scriptures'] == slide['scriptures']
            assert first_page['diagram']['origin'] == '另一講' and 'asset-bytes' not in prompt
            return {'entries': spec['entries']}

    candidate = extract_entries(spec, graph, audio, verses, Replay())
    built = compile_passage(candidate, graph, audio, verses)
    entry, = built['entries']
    assert entry['listening_unit']['continued']
    assert entry['slide_refs'] == [{'at':1.5,'title':'對讀兩約'}]
    slide['points'][0]['text'] = '已修改'
    with pytest.raises(ValueError, match='outline changed'):
        compile_passage(built, graph, audio, verses)

def test_multiple_stretches_exclude_omitted_audio_slides_and_duration():
    spec, graph, audio, verses = material()
    rec = audio['sections'][0]['sermons'][0]
    rec['stretches'] = [dict(start=0,end=3),dict(start=3,end=4,left_out=True),dict(start=4,end=10)]
    rec['slides'] = [dict(at=2,seconds=1,title='開頭'), dict(at=3,seconds=1,title='旁題'),
                     dict(at=4,seconds=1,title='接回')]
    built = compile_passage(spec, graph, audio, verses)
    row, = built['entries']
    assert row['segments'] == [[2,3],[4,5]]
    assert [s['title'] for s in row['slide_refs']] == ['開頭','接回']
    assert compile_passage(built, graph, audio, verses) == built
    rec['stretches'][0]['end'] = 2.5
    with pytest.raises(ValueError, match='segments changed'):
        compile_passage(built, graph, audio, verses)


def test_trial_retains_failed_selection_without_orphaning_its_extensions():
    spec, graph, audio, verses = material()
    good, = spec['entries']
    spec['entries'] = [dict(good, id='bad', nodes=['absent']),
                       dict(good, id='child', extension_of='bad'), good]
    result = compile_passage(spec, graph, audio, verses, candidate=True)
    assert [e['id'] for e in result['entries']] == ['e']
    assert [r['entry'] for r in result['rejected_entries']] == spec['entries'][:2]


def test_joined_transcript_line_has_only_two_verified_time_boundaries():
    from backend.pipeline.scripture_study_entries import boundary

    _, graph, _, _ = material()
    sentences = graph['sentences']
    transcript = [dict(at=3, end=7, text='另一個問題\n\n所以')]
    assert boundary(sentences, 3, transcript, edge='start')['at'] == 3
    assert boundary(sentences, 4, transcript, edge='end')['end'] == 7
    for position, edge in [(4, 'start'), (3, 'end')]:
        with pytest.raises(ValueError, match='unresolved'):
            boundary(sentences, position, transcript, edge=edge)
    sentences[3]['source_id'] = '另一講'
    with pytest.raises(ValueError, match='unresolved'):
        boundary(sentences, 3, transcript, edge='start')


@pytest.mark.parametrize('variant', ['identical', 'conflict', 'independent'])
def test_entry_identity_across_sources(variant):
    spec, graph, audio, verses = material()
    first = spec['entries'][0]
    other = deepcopy(first)
    if variant == 'conflict':
        other['verses'] = [17, 17]
    elif variant == 'independent':
        other.update(id='second', title='另一題', verses=[18, 18])

    class Replay:
        model = 'fixture'

        def generate_json(self, system, prompt, schema):
            return {'entries': [first, other]}

    result = extract_entries(spec, graph, audio, verses, Replay())
    if variant == 'conflict':
        with pytest.raises(ValueError, match='duplicate'):
            compile_passage(result, graph, audio, verses)
    else:
        rows = compile_passage(result, graph, audio, verses)['entries']
        assert len(rows) == (1 if variant == 'identical' else 2)
        assert rows[0]['verses'] == first['verses']


def test_reading_matches_are_hints_only_for_unique_whole_verses():
    from backend.pipeline.scripture_study_entries import reading_matches

    target = {'3': '跟着他到這裏。', '4': '重複', '5': '重複', '6': '事情完了。'}
    lines = [{'text': text} for text in ['「跟著他到這裡！', '重複', '事情', '事情完了。」']]
    assert reading_matches(lines, target) == [{'position': 1, 'verse': 3}, {'position': 4, 'verse': 6}]


@pytest.mark.parametrize("paraphrase", [False, True])
def test_same_question_different_ids_redirects_extensions(paraphrase):
    spec, graph, audio, verses = material()
    graph["nodes"]["Q"] = {"at": [3]}
    graph["question_states"] = [{"question_id": "Q", "state": "answered"}] if paraphrase else []
    main = spec["entries"][0]
    main["nodes"] = ["C1", "Q"]
    other = dict(main, id="alias", title="另一種問法" if paraphrase else main["title"] + "？",
                 intro="換個導讀", nodes=["Q", "C1"])
    child = dict(main, id="child", title="延伸", extension_of="alias", nodes=["C1"])
    spec["entries"] += [other, child]
    compiled = compile_passage(spec, graph, audio, verses)
    assert [row["id"] for row in compiled["entries"]] == ["e", "child"]
    assert compiled["entries"][1]["extension_of"] == "e"
    assert compile_passage(compiled, graph, audio, verses) == compiled


def test_distinct_questions_share_playback_and_verses():
    spec, graph, audio, verses = material()
    graph["nodes"]["Q2"] = {"at": [3]}
    spec["entries"].append(dict(spec["entries"][0], id="second", nodes=["Q2"], title="另一題"))
    assert len(compile_passage(spec, graph, audio, verses)["entries"]) == 2


def test_extract_prompt_aligns_exclusion_and_structural_constraints_with_reviewer():
    from backend.pipeline.scripture_study_entries import EXTRACT_PROMPT

    for phrase in (
        "絕不可僅憑投影片標註或單元歸屬建立入口",
        "只收錄實際展開目標經文",
        "例證、牧養勸勉、僅短暫順帶提到",
        "嚴禁把與目標經文無關的旁引他章或他卷講解掛到目標章經節上",
        "此類回扣本段主旨的專題展開應收錄為本段的主入口延續或延伸入口",
        "讀經但明確延後、未實際展開講解的經節不計入 verses",
        "不得把中間跳過或未展開的經節拉進 verses",
        "首題不可把留待後段講解或從未講解的經節一併填入",
        "positions[0] 必須往前包進該核心論證的起點",
        "不可為了單純詞語呼應而把整單元開頭通讀或無關插話併入本題",
        "嚴禁跨越不同 source 的邊界",
        "不可因「不重列同題」而遺漏續講錄音",
        "若新堂只是簡短前情回顧",
        "仍屬目標章的有效專題入口，不可誤回空陣列",
        "若輸入含有 omitted_positions 或 omitted_nodes",
        "落在該入口自己的 positions[0]..positions[1] 閉區間內",
        "延伸題也不可引用只出現在父題範圍內的節點",
        "嚴禁超出原話",
    ):
        assert phrase in EXTRACT_PROMPT


def test_study_packet_marks_omitted_and_unresolved_positions_and_nodes():
    from backend.pipeline.scripture_study_entries import study_packet

    spec, graph, audio, verses = material()
    rec = audio["sections"][0]["sermons"][0]
    rec["stretches"] = [dict(start=0, end=2), dict(start=2, end=3, left_out=True), dict(start=3, end=10)]
    graph["nodes"]["OMIT"] = {"at": [3]}
    pkt = study_packet(spec, graph, audio, verses)
    assert 3 in pkt["omitted_positions"]
    assert "OMIT" in pkt["omitted_nodes"]


def test_extract_prompt_carries_target_verse_and_thesis_invariants():
    from backend.pipeline.scripture_study_entries import EXTRACT_PROMPT

    assert "逐節對照 target 的和合本經文內容" in EXTRACT_PROMPT
    assert "不可因 reading_matches 為空就直接照抄投影片" in EXTRACT_PROMPT
    assert "開頭主旨釋經必須留在入口內" in EXTRACT_PROMPT
    assert "不可誤判為單純牧養勸勉而回空陣列" in EXTRACT_PROMPT
    assert "多處平行經文並列引用的佐證之一" in EXTRACT_PROMPT
    assert "必須回空陣列" in EXTRACT_PROMPT
    assert "短暫引用目標章某節作為複習或例證" in EXTRACT_PROMPT
    assert "橫跨大段無關插敘或歷史故事" in EXTRACT_PROMPT
    assert "前堂先以他卷經文完整建立核心神學前提" in EXTRACT_PROMPT
    assert "不可因「不重列同題」或「前堂援引他卷」而遺漏" in EXTRACT_PROMPT
    assert "該段總體結構釋經本身必須另立涵蓋全段經節的總覽入口" in EXTRACT_PROMPT
    assert "不可誤回空陣列" in EXTRACT_PROMPT
    assert "把相鄰的他章獨立釋經" in EXTRACT_PROMPT
    assert "不可借用下一段才區分的新概念" in EXTRACT_PROMPT
    assert "絕不可為了避開長例證而把例證前的總論／前提切掉" in EXTRACT_PROMPT
    assert "不可在例證前過早截斷 positions[1]" in EXTRACT_PROMPT
    assert "必須保留在實際延伸的父題經節上" in EXTRACT_PROMPT
    assert "包括緊接同章 previous_unit 之後" in EXTRACT_PROMPT
    assert "針對看似反例的經文" in EXTRACT_PROMPT
    assert "比照父入口的完整起訖範圍" in EXTRACT_PROMPT
    assert "絕不可把該大段離題閒談併入 positions[1]" in EXTRACT_PROMPT
    assert "明示「把上禮拜所講的觀念簡單複習一下」" in EXTRACT_PROMPT
    assert "結尾僅用約一分鐘簡短宣讀總結投影片" in EXTRACT_PROMPT
    assert "援引他卷經文如羅 8:2–4 展開數分鐘完整神學論證" in EXTRACT_PROMPT
    assert "就把 verses 拉成跨越未講解經節" in EXTRACT_PROMPT
    assert "跳過該簡短重述與無關旁論" in EXTRACT_PROMPT
    assert "口頭謙稱「複習上週內容」" in EXTRACT_PROMPT
    assert "留待後續入口才展開的後半句寫成該入口主標題" in EXTRACT_PROMPT
    assert "絕不可將該他章問答旁支誤掛到目標節建題" in EXTRACT_PROMPT
    assert "他章問答脈絡中夾雜長篇個人例證" in EXTRACT_PROMPT
    assert "續講錄音開頭（標有「（續）」）若以數分鐘完整連讀經文" in EXTRACT_PROMPT
    assert "以「我再給你們看幾處聖經」將目標章某節與他章經文並列舉證" in EXTRACT_PROMPT
    assert "絕不可只填開頭小段" in EXTRACT_PROMPT
    assert "只保留後堂完整入口" in EXTRACT_PROMPT
