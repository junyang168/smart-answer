"""Tests for offline transcript refinement Eval-First grader (#859)."""

from backend.pipeline.transcript_gemini_audio import _guardrail_violation, apply_turn_patches, words
from backend.pipeline.transcript_proofreading_layout import mark_repetition, proofreading_speaker_text
from backend.pipeline.transcript_refinement_eval import grade


def test_words_handles_silent_completed_response_without_steps():
    raw = {"model": "gemini-3.5-transcribe", "status": "completed", "usage": {"total_output_tokens": 0}}
    assert words(raw, "3ab", 0, 45, 0, 47) == []


def test_proofreading_speaker_text_merges_same_role_across_window_clusters():
    cues = [
        {"speaker": "w0:spk:0", "text": "因為那裏明講說"},
        {"speaker": "w1:unknown", "text": "因為那時候必有大災難。"},
    ]
    roles = {"w0:spk:0": "professor", "w1:unknown": "professor"}
    text, turns = proofreading_speaker_text(cues, roles)
    assert len(turns) == 2
    assert text == "因為那裏明講說因為那時候必有大災難。"


def test_mark_repetition_supports_bounded_false_starts_and_protects_negation():
    text = "我就：「那只要走一個、找一個方法，不可這樣做。"
    # Bounded false start allowed when audio-backed
    out = mark_repetition(text, "我就：「那只要走一個、找", "那只要走一個、找", allow_false_start=True)
    assert out == "~~我就：「~~那只要走一個、找一個方法，不可這樣做。"
    # Negation must remain blocked even with allow_false_start=True
    neg_blocked = mark_repetition(text, "不可這樣做", "這樣做", allow_false_start=True)
    assert neg_blocked == text
    # Legacy mode does not delete non-adjacent false starts
    legacy = mark_repetition(text, "我就：「那只要走一個、找", "那只要走一個、找", allow_false_start=False)
    assert legacy == text


def test_codex_saved_call_persists_and_reuses_subscription_response(tmp_path, monkeypatch):
    from backend.pipeline import codex_subscription_client, transcript_gemini_proofreading as flow

    calls = []

    class FakeCodex:
        def __init__(self, *, model, reasoning_effort, max_output_tokens):
            self.last_usage = {"input_tokens": 10, "output_tokens": 5}

        def generate_json(self, prompt, user_text, schema):
            calls.append((prompt, user_text))
            return {"o": ["1|我們|^|1"]}

    monkeypatch.setattr(codex_subscription_client, "CodexSubscriptionClient", FakeCodex)
    schema = {"type": "object", "properties": {"o": {"type": "array"}}, "required": ["o"]}
    first = flow.codex_saved_call(tmp_path, "combined", "gpt-6.1-sol", "medium", 12000, "p", "u", schema, input_record=[[1, "a", "b"]])
    second = flow.codex_saved_call(tmp_path, "combined", "gpt-6.1-sol", "medium", 12000, "p", "u", schema, input_record=[[1, "a", "b"]])
    assert first == second == {"o": ["1|我們|^|1"]}
    assert len(calls) == 1


def test_apply_turn_patches_blocks_freestyling_and_applies_valid_fixes():
    orig = "我常常跟Asbury學生講啊，立人立人要方向。"
    patches = [
        {"id": "turn-1", "old": "講啊", "new": "講", "occurrence": 1, "reason": "drop particle"},
        {"id": "turn-1", "old": "Asbury", "new": "阿茲", "occurrence": 1, "reason": "transliterate"},
        {"id": "turn-1", "old": "立人立人", "new": "leader, leader", "occurrence": 1, "reason": "english"},
        {"id": "turn-1", "old": "方向", "new": "犯姦淫", "occurrence": 1, "reason": "theology term"},
    ]
    updated, applied, rejected = apply_turn_patches(orig, patches)
    assert updated == "我常常跟Asbury學生講啊，leader, leader要犯姦淫。"
    assert len(applied) == 2
    assert {r["reject_reason"] for r in rejected} == {"particle_or_punct_only", "english_to_transliteration_blocked"}


def test_guardrail_rejects_severe_truncation_and_allows_normal_polish():
    orig = "這是一段教授在課堂上解釋馬太福音十九章與第五章關聯的完整逐字稿內容，包含背景說明與舉例。"
    normal = "這是一段教授在課堂上解釋馬太福音第十九章與第五章關聯的完整逐字稿內容，包含背景說明與舉例。"
    truncated = "教授解釋馬太福音十九章。"
    assert _guardrail_violation(orig, normal) is None
    assert _guardrail_violation(orig, truncated) is not None
    assert _guardrail_violation("對啊", "對啊，沒錯。") is None


def test_identical_transcript_scores_perfect():
    paras = [
        {"index": "1", "start": 0.0, "end": 10.0,
         "text": "**教授**：我們~~那個~~那個不應該這樣做。\n\n**聽眾**：為什麼呢？"},
        {"index": "2", "start": 10.0, "end": 20.0,
         "text": "**教授**：因為馬太福音第19章講得很清楚。"},
    ]
    res = grade(paras, paras, {"timing_review_count": 0, "omissions_for_review": 0})
    assert res["c1_fidelity"]["text_cer"] == 0.0
    assert res["c1_fidelity"]["negation_diffs_count"] == 0
    assert res["c1_fidelity"]["number_diffs_count"] == 0
    assert res["c2_speakers"]["audience_turn_recall"] == 1.0
    assert res["c2_speakers"]["audience_char_precision"] == 1.0
    assert res["c3_soft_deletions"]["precision"] == 1.0
    assert res["c3_soft_deletions"]["recall"] == 1.0
    assert res["c4_burden"]["estimated_human_edits"] == 0


def test_detects_negation_flip_missed_audience_and_over_deletion():
    key = [
        {"index": "1", "start": 0.0, "end": 10.0,
         "text": "**教授**：這不是他的意思。\n\n**聽眾**：那安息日怎麼辦？"},
        {"index": "2", "start": 10.0, "end": 20.0,
         "text": "**教授**：這很重要，非常重要。~~那個~~那個我講過。"},
    ]
    cand = [
        {"index": "1", "start": 0.0, "end": 10.0,
         "text": "**教授**：這是他的意思。那安息日怎麼辦？"},
        {"index": "2", "start": 10.0, "end": 20.0,
         "text": "**教授**：這很重要，~~非常重要~~。那個那個我講過。"},
    ]
    res = grade(key, cand, {"timing_review_count": 1, "omissions_for_review": 2})
    assert res["c1_fidelity"]["negation_diffs_count"] == 1
    assert res["c2_speakers"]["audience_turn_recall"] == 0.0
    assert res["c3_soft_deletions"]["over_deletions_count"] == 1
    assert res["c3_soft_deletions"]["missed_deletions_count"] == 1
    assert res["c4_burden"]["timing_review_count"] == 1
    assert res["c4_burden"]["omissions_for_review"] == 2
