import copy
import pytest
from backend.tests.test_transcript_review import setup, adopted, op
from backend.api.sc_api.transcript_review import ReviewError

ITEM = '講道 test'


def held(setup, reason):
    store, _, _ = setup; adopted(setup)
    with store.lock(ITEM):
        rows, c = store.load(ITEM); c = copy.deepcopy(c)
        c['timing_quality'] = {'status': 'editor_draft_only',
            'source_holds': {'1': {'reason': reason, 'evidence': {'text': '到外面去'}},
                             '2': {'reason': 'possible_omission', 'evidence': {'text': '另一項'}}},
            'paragraph_states': {'1': {'status': 'withheld', 'method': 'original_word'}, '2': {'status': 'withheld'}}}
        store.commit(ITEM, 'a', 'source-notice-fixture', {}, rows, c, 'edit')
    return store, store.document('a', ITEM)


@pytest.mark.parametrize('reason', ['possible_omission', 'asr_coverage_unverified'])
def test_direct_edit_settles_only_its_asr_notice_without_extra_confirmation(setup, reason):
    store, d = held(setup, reason)
    old = copy.deepcopy(d['context']['timing_quality']['source_holds']['1'])
    result = store.mutate('a', ITEM, op(d, operations=[{'kind': 'text', 'id': '1', 'text': '人工改字~~重複~~到外面去。'}]))
    c = store.load(ITEM)[1]
    assert '1' not in result['timing_quality']['source_holds']
    assert '2' in c['timing_quality']['source_holds']
    review = c['source_hold_reviews']['1'][0]
    assert review['hold'] == old and review['method'] == 'human_text_edit' and review['actor'] == 'a'
    assert review['before_content_sha256'] == d['paragraph_shas']['1']
    assert 'p:1' not in c['reviews']
    assert c['paragraph_bindings'] == d['context']['paragraph_bindings']


@pytest.mark.parametrize('reason', ['possible_omission', 'asr_coverage_unverified'])
def test_ordinary_confirmation_also_settles_the_notice_without_another_button(setup, reason):
    store, d = held(setup, reason)
    store.mutate('a', ITEM, op(d, operations=[{'kind': 'paragraph_review', 'id': '1', 'decision': 'confirmed',
                                            'content_sha256': d['paragraph_shas']['1']}]))
    rows, c = store.load(ITEM)
    assert rows == d['script'] and c['reviews']['p:1']['decision'] == 'confirmed'
    assert c['source_hold_reviews']['1'][0]['method'] == 'human_paragraph_review'
    assert '1' not in c['timing_quality']['source_holds'] and '2' in c['timing_quality']['source_holds']


@pytest.mark.parametrize('reason', ['transcript_content_ambiguity', 'unintelligible_recording_noise'])
def test_editing_does_not_clear_other_kinds_of_source_problem(setup, reason):
    store, d = held(setup, reason)
    store.mutate('a', ITEM, op(d, operations=[{'kind': 'text', 'id': '1', 'text': '改了一個字。'}]))
    d = store.document('a', ITEM)
    assert '1' in d['context']['timing_quality']['source_holds']
    with pytest.raises(ReviewError):
        store.mutate('a', ITEM, op(d, operations=[{'kind': 'paragraph_review', 'id': '1', 'decision': 'confirmed',
                                                'content_sha256': d['paragraph_shas']['1']}]))


def test_stale_confirmation_does_not_remove_notice_or_write_a_review(setup):
    store, d = held(setup, 'possible_omission')
    with pytest.raises(ReviewError):
        store.mutate('a', ITEM, op(d, operations=[{'kind': 'paragraph_review', 'id': '1', 'decision': 'confirmed',
                                                'content_sha256': '0' * 64}]))
    assert store.document('a', ITEM) == d


def test_noop_text_and_question_do_not_pretend_a_notice_was_addressed(setup):
    store, d = held(setup, 'possible_omission')
    store.mutate('a', ITEM, op(d, operations=[{'kind': 'text', 'id': '1', 'text': d['script'][0]['text']}]))
    d = store.document('a', ITEM)
    store.mutate('a', ITEM, op(d, operations=[{'kind': 'paragraph_review', 'id': '1', 'decision': 'question',
                                            'content_sha256': d['paragraph_shas']['1']}]))
    assert '1' in store.load(ITEM)[1]['timing_quality']['source_holds']
