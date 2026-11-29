import pytest
from backend.pipeline.slide_transcript_trial import packet,grade,validate

TEXT='syntheke是普通，diatheke是一定。berit。'
KEY={'correction_candidates':[{'old':'普通','expected':'合同','occurrence':1},{'old':'一定','expected':'遺命','occurrence':1}]}

def answer(proposals):
    return {'proposals':[{'old':a,'new':b,'occurrence':1,'confidence':'uncertain','reason':'context candidate','slide_event_ids':[]} for a,b in proposals],
            'audio_verified':False,'limitations':['No audio input']}

def test_key_is_not_part_of_either_model_packet():
    material={'target_paragraph':{'text':TEXT},'context_paragraphs':[],
        'events':[{'event_id':'c-1','time_ms':1,'markdown':{'text':'合同'}}], 'key':KEY}
    control=packet(material,False);treatment=packet(material,True)
    assert set(control)=={'target_paragraph','context_paragraphs'}
    assert {k:v for k,v in treatment.items() if k!='slides'}==control

@pytest.mark.parametrize('edits,covered,missing,extra',[
    ([],0,2,0),([('普通','合同')],1,1,0),([('普通','合同'),('一定','遺命')],2,0,0),
    ([('syntheke是普通，diatheke是一定','syntheke是合同，diatheke是遺命')],2,0,0),
    ([('普通','合同'),('一定','遺命'),('berit','berith')],2,0,1)])
def test_exact_key_grading_does_not_hide_extra_edits(edits,covered,missing,extra):
    r=grade(answer(edits),TEXT,KEY,set())
    assert (r['covered'],r['missing'],r['extra'])==(covered,missing,extra)

def test_no_audio_claim_or_invented_slide_or_overlap_can_pass():
    a=answer([]);a['audio_verified']=True
    with pytest.raises(ValueError):validate(a,TEXT,set())
    a=answer([('普通','合同')]);a['proposals'][0]['slide_event_ids']=['invented']
    with pytest.raises(ValueError):validate(a,TEXT,set())
    with pytest.raises(ValueError):validate(answer([('普通','合同'),('普通','合同')]),TEXT,set())
