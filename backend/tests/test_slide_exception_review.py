import shutil
import json
import uuid
import pytest
from backend.tests.test_transcript_review import setup, adopted, op
from backend.api.sc_api.transcript_review import atomic, file_hash, ReviewError

ITEM = '講道 test'


def imported(setup, *, repaired=False, passed=True, issues=None):
    store, root, _ = setup
    doc = adopted(setup)
    rows, c = store.load(ITEM)
    g = c['groups'][0]
    aid = c['occurrences'][g['slide_id']]['asset_id']
    a = c['visual_assets'][aid]
    target = store.folder(ITEM) / 'assets' / aid / 'reconstruction.svg'
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root/a['image'],target.parent/'original.png')
    a['image']=str((target.parent/'original.png').relative_to(root))
    target.write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>心 καρδία</text></svg>')
    a.update(svg_path=str(target.relative_to(root)), svg_sha256=file_hash(target),
             fidelity_review={'status': 'passed' if passed else 'needs_review',
                              'issues': issues if issues is not None else ([] if passed else ['希臘文不清楚']), 'repaired': repaired})
    g.update(needs_review=repaired)
    request={'operation_id':uuid.uuid4().hex,'operations':[{'kind':'attach_visual_slides','id':g['id']}]}
    with store.lock(ITEM):
        store.commit(ITEM,'pipeline',request['operation_id'],request,rows,c,'import_slide_bindings')
    return store, root, g['id'], aid


@pytest.mark.parametrize('repaired',[False,True])
def test_passed_original_or_repaired_import_needs_no_human_confirmation(setup,repaired):
    store,root,gid,aid=imported(setup,repaired=repaired)
    doc=store.document('a',ITEM)
    assert doc['slide_review_status'][gid]['status']=='automatic'
    assert 'g:'+gid not in doc['context']['reviews']
    # Confirm only speech. No synthetic human slide review is inserted to publish.
    result=store.mutate('a',ITEM,op(doc,operations=[{'kind':'paragraph_review','id':p['index'],
        'decision':'confirmed','content_sha256':doc['paragraph_shas'][p['index']]} for p in doc['script']]))
    assert result['slide_review_status'][gid]['status']=='automatic'
    store.publish('a',ITEM,op(store.document('a',ITEM)))
    assert 'g:'+gid not in store.document('a',ITEM)['context']['reviews']
    saved=json.loads((root/'script_published'/f'{ITEM}.json').read_text())
    assert '<text>心 καρδία</text>' in saved['script'][0]['text']


@pytest.mark.parametrize('change',['image','svg','ocr','placement','paragraph','audit','receipt','uncertain'])
def test_auto_review_invalidates_changed_evidence_or_binding(setup,change):
    store,root,gid,aid=imported(setup)
    rows,c=store.load(ITEM)
    if change in ('image','svg'):
        field='image' if change=='image' else 'svg_path'
        (root/c['visual_assets'][aid][field]).write_bytes(b'changed')
    elif change=='receipt':
        for p in store.folder(ITEM).glob('operations/*.json'):
            import json
            saved=json.loads(p.read_text())
            saved['result']['revision_sha256']='wrong'
            atomic(p,saved)
    else:
        if change=='ocr':c['visual_assets'][aid]['content']['text_regions'][0]['text']='changed'
        if change=='placement':c['groups'][0]['before_paragraph_id']=rows[1]['index']
        if change=='paragraph':
            from backend.api.sc_api.transcript_review import digest
            rows[0]['text']='changed'
            c['script_sha256']=digest(rows)
        if change=='uncertain':c['visual_assets'][aid]['content']['text_regions'][0]['uncertain']=True
        if change=='audit':c['visual_assets'][aid]['fidelity_review']['status']='needs_review'
        atomic(store.folder(ITEM)/'context.json',c)
        atomic(root/'script_review'/f'{ITEM}.json',rows)
    expected='automatic' if change=='paragraph' else 'requires_review'
    assert store.document('a',ITEM)['slide_review_status'][gid]['status']==expected


def test_negative_fidelity_and_legacy_sources_remain_manual(setup):
    store,root,_=setup
    doc=adopted(setup)
    assert {v['status'] for v in doc['slide_review_status'].values()}=={'requires_review'}


def test_unresolved_import_does_not_pass_or_publish(setup):
    store,root,gid,aid=imported(setup,passed=False)
    doc=store.document('a',ITEM)
    assert doc['slide_review_status'][gid]['status']=='requires_review'
    store.mutate('a',ITEM,op(doc,operations=[{'kind':'paragraph_review','id':p['index'],
        'decision':'confirmed','content_sha256':doc['paragraph_shas'][p['index']]} for p in doc['script']]))
    with pytest.raises(ReviewError,match='1 組投影片'):
        store.publish('a',ITEM,op(store.document('a',ITEM)))


def test_human_question_overrides_automatic_and_can_be_resolved(setup):
    store,root,gid,aid=imported(setup)
    for decision,wanted in [('question','requires_review'),('confirmed','confirmed')]:
        doc=store.document('a',ITEM)
        result=store.mutate('a',ITEM,op(doc,operations=[{'kind':'group_review','id':gid,
            'decision':decision,'content_sha256':doc['group_shas'][gid]}]))
        assert result['slide_review_status'][gid]['status']==wanted
        assert store.document('a',ITEM)['slide_review_status'][gid]['status']==wanted


def test_punctuation_width_only_is_automatic_without_changing_original_verdict(setup):
    store,root,gid,aid=imported(setup,passed=False,issues=['冒號及逗號誤提取為半形標點符號'])
    doc=store.document('a',ITEM)
    assert doc['slide_review_status'][gid]['status']=='automatic'
    assert '排版容差' in doc['slide_review_status'][gid]['reason']
    assert doc['context']['visual_assets'][aid]['fidelity_review']['status']=='needs_review'
    assert 'g:'+gid not in doc['context']['reviews']
    store.mutate('a',ITEM,op(doc,operations=[{'kind':'paragraph_review','id':p['index'],
        'decision':'confirmed','content_sha256':doc['paragraph_shas'][p['index']]} for p in doc['script']]))
    store.publish('a',ITEM,op(store.document('a',ITEM)))


@pytest.mark.parametrize('issues',[
    ['半形標點差異及遺漏經文'], ['缺少逗號'], ['希臘文重音符號遺漏'],
    ['冒號及逗號誤提取為半形標點符號','文字遺漏'], ['全形字母變為半形字母'],
])
def test_formatting_tolerance_never_masks_content_findings(setup,issues):
    store,root,gid,aid=imported(setup,passed=False,issues=issues)
    assert store.document('a',ITEM)['slide_review_status'][gid]['status']=='requires_review'
