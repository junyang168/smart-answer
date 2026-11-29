import copy
import hashlib
import pytest
from backend.pipeline.slide_transcript_prompt_calibration import (
    packet, validate, grade, summary, normalized, postimage, review_validate, reviewed_answer)

TEXT='甲是普通，乙是一定。berit。終身可服用的約。'
CASE={'id':'test','target_paragraph':{'index':'1','text':TEXT},'context_paragraphs':[],
      'events':[{'event_id':'s1','kind':'text','markdown':{'text':'合同 遺命'},'explanation_binding':{'paragraph_id':'1'}}],
      'key':'must not leak','split':'development'}
KEY={'expected_corrections':[{'old':'普通','new':'合同','occurrence':1},{'old':'一定','new':'遺命','occurrence':1}],
     'expected_ambiguities':[{'old':'終身可服用的約'}]}

def answer(edits=(),issues=()):
    return {'proposals':[{'old':a,'new':b,'occurrence':1,'reason':'context','slide_event_ids':['s1']} for a,b in edits],
            'issues':[{'old':s,'occurrence':1,'reason':'two alternatives','slide_event_ids':['s1']} for s in issues]}

def test_packet_has_only_text_and_images_metadata_no_key_or_split():
    p=packet(CASE)
    assert set(p)=={'target_paragraph','context_paragraphs','slides'}
    assert 'must not leak' not in str(p)
    assert 'key' not in p and 'split' not in p

@pytest.mark.parametrize('edits,covered,missing,extra',[
    ([],0,2,0),([('普通','合同')],1,1,0),
    ([('普通','合同'),('一定','遺命')],2,0,0),
    ([('甲是普通，乙是一定','甲是合同，乙是遺命')],2,0,0),
    ([('普通','合同'),('berit','berith')],1,1,1)])
def test_grading_catches_misses_and_preservation_failures(edits,covered,missing,extra):
    r=grade(answer(edits),CASE,KEY)
    assert (r['covered'],r['missing'],r['extra'])==(covered,missing,extra)
    assert not r['exact']  # must also retain and flag the real ambiguity

def test_zero_edits_and_generic_issue_cannot_fake_perfect_score():
    assert not grade(answer(),CASE,KEY)['exact']
    assert grade(answer(issues=['的']),CASE,KEY)['unnecessary_human']==1
    assert grade(answer(issues=['的']),CASE,KEY)['ambiguities_missing']==1
    r=grade(answer([('普通','合同'),('一定','遺命')],['終身可服用的約']),CASE,KEY)
    assert r['exact'] and r['ambiguities_found']==1
    r=summary([{'grade':r}]);assert r['precision']==r['recall']==1 and r['exact']==1

def test_format_policy_does_not_hide_letter_changes_or_latin_normalization():
    assert normalized('καί，Ａ')==normalized('καὶ,A')
    assert normalized('καί')!=normalized('κατά')
    assert normalized('berit')!=normalized('berith')
    assert normalized('é')!=normalized('e')

def test_bad_occurrences_overlaps_and_unprovided_images_fail():
    with pytest.raises(ValueError):validate(answer([('普通','甲'),('普通','乙')]),CASE)
    a=answer([('普通','甲')]);a['proposals'][0]['slide_event_ids']=['invented']
    with pytest.raises(ValueError):validate(a,CASE)
    a=answer([('普通','甲')]);a['proposals'][0]['occurrence']=True
    with pytest.raises(ValueError):validate(a,CASE)

def test_review_must_bind_exact_postimage_and_cover_every_edit_once():
    a=validate(answer([('普通','合同')],['終身可服用的約']),CASE)
    r={'postimage_sha256':hashlib.sha256(postimage(TEXT,a['proposals']).encode()).hexdigest(),
       'unchanged_preserved':True,'edit_verdicts':[{'id':'edit-1','decision':'approve','reason':'supported'}],
       'issue_verdicts':[{'id':'issue-1','decision':'needs_human','reason':'unresolved'}]}
    review_validate(r,a,TEXT)
    assert reviewed_answer(r,a)==answer([('普通','合同')],['終身可服用的約'])
    for field,value in [('postimage_sha256','wrong'),('edit_verdicts',[]),('unchanged_preserved',False)]:
        bad=copy.deepcopy(r);bad[field]=value
        with pytest.raises(ValueError):review_validate(bad,a,TEXT)
    bad=copy.deepcopy(r);bad['edit_verdicts']*=2
    with pytest.raises(ValueError):review_validate(bad,a,TEXT)

def test_selection_requires_better_raw_generation_without_holdout_regression():
    from backend.pipeline.slide_transcript_prompt_report import choose, BAD
    old={**{k:0 for k in BAD},'missing':1,'exact':7}
    improved={**old,'missing':0,'exact':8}
    assert choose({'v0':{'development':old,'holdout':old},'v1':{'development':improved,'holdout':old}})=='v1'
    assert choose({'v0':{'development':old,'holdout':old},'v1':{'development':improved,'holdout':{**old,'extra':1}}})=='v0'
    assert choose({'v0':{'development':old,'holdout':old},'v1':{'development':old,'holdout':old}})=='v0'

def test_edit_effect_equivalence_accepts_narrower_or_split_span_but_not_extra_change():
    from backend.pipeline.slide_transcript_edit_grading import equivalent_edits
    text='主這主這'
    expected=[{'start':0,'end':2,'old':'主這','new':'指這'}]
    narrow=[{'start':0,'end':1,'old':'主','new':'指'}]
    assert equivalent_edits(text,narrow,expected,normalized)==({0},[])
    wrong_occurrence=[{**narrow[0],'start':2,'end':3}]
    covered,extra=equivalent_edits(text,wrong_occurrence,expected,normalized)
    assert not covered and extra==wrong_occurrence
    extra_letter=[{'start':0,'end':2,'old':'主這','new':'指那'}]
    covered,extra=equivalent_edits(text,extra_letter,expected,normalized)
    assert not covered and extra==extra_letter
    split=[{'start':0,'end':1,'old':'主','new':'指'},{'start':1,'end':2,'old':'這','new':'那'}]
    both=[{**expected[0],'new':'指那'}]
    assert equivalent_edits(text,split,both,normalized)==({0},[])

def test_actual_grader_credits_narrow_exact_equivalent_key_edit():
    c={**CASE,'target_paragraph':{'index':'1','text':'主這主這'}}
    k={'expected_corrections':[{'old':'主這','new':'指這','occurrence':1}], 'expected_ambiguities':[]}
    r=grade(answer([('主','指')]),c,k)
    assert (r['covered'],r['missing'],r['extra'],r['exact'])==(1,0,0,True)
