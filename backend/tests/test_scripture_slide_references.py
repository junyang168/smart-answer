import pytest
from backend.tests.test_transcript_review import setup, adopted
from backend.tests.test_slide_editor_alignment import _write_fake_evidence
from backend.api.sc_api.transcript_review import ReviewError, atomic, file_hash, read
from backend.pipeline.scripture_slide_references import install, listing, image_path
from backend.pipeline.slide_material_source import build_slide_material_package

ITEM = '講道 test'


def saved_run(setup, tmp_path):
    store, root, _ = setup; d = adopted(setup)
    run = tmp_path / 'run'; run.mkdir()
    atomic(run / 'script.json', d['script']); atomic(run / 'context.json', d['context'])
    ev = _write_fake_evidence(run / 'part-0000')
    data = read(ev / 'slide_evidence.json'); data['source_video_sha256'] = d['context']['source_video_sha256']
    data['assets'][0]['image_sha256'] = file_hash(ev / data['assets'][0]['original_image'])
    atomic(ev / 'slide_evidence.json', data)
    b = {'event_id': 'e-00', 'asset_id': 'a1', 'time_ms': 235000, 'category': 'pure_scripture_only',
         'important': False, 'aligned_paragraph_id': d['script'][0]['index']}
    alignment = run / 'part-0000/alignment'; alignment.mkdir()
    atomic(alignment / 'editor_slide_bindings.json', {'transcript_sha256': file_hash(run / 'script.json'),
        'context_sha256': file_hash(run / 'context.json'), 'slide_evidence_sha256': file_hash(ev / 'slide_evidence.json'),
        'bindings': [b]})
    return store, root, d, run


def test_reference_install_and_read_do_not_change_editor_or_argument_sources(setup, tmp_path):
    store, root, before, run = saved_run(setup, tmp_path)
    argument_before = build_slide_material_package(root, ITEM)
    result = install(store, ITEM, run, 'a')
    assert result['references'] == 1
    assert store.document('a', ITEM) == before
    assert build_slide_material_package(root, ITEM) == argument_before
    values = listing(store, ITEM, 'a')['references']
    assert len(values) == 1 and values[0]['before_paragraph_id'] == before['script'][0]['index']
    assert values[0]['role'] == 'scripture_reference_only' and values[0]['alignment_role'] == 'layout_anchor_only'
    assert file_hash(image_path(store, ITEM, 'e-00', 'a')) == values[0]['image_sha256']
    assert listing(store, ITEM, 'a', asset_url_prefix='/api/sc_api/beta/review_document')['references'][0]['href'].startswith('/api/sc_api/beta/')
    assert install(store, ITEM, run, 'a') == result
    assert store.document('a', ITEM) == before


def test_reference_install_allows_authenticated_editor_on_unassigned_or_other_owner_item(setup, tmp_path):
    store, root, before, run = saved_run(setup, tmp_path)
    # Remove assignment so no one currently owns the sermon
    sermons_path = root / 'config/sermon.json'
    sermons = read(sermons_path)
    for row in sermons:
        if row['item'] == ITEM:
            row['assigned_to'] = None
            row['assignment_epoch'] = None
    atomic(sermons_path, sermons)
    result = install(store, ITEM, run, 'a')
    assert result['references'] == 1
    assert len(listing(store, ITEM, 'a')['references']) == 1
    with pytest.raises(ReviewError):
        install(store, ITEM, run, 'not-a-user')


@pytest.mark.parametrize('fault', ['image', 'classification', 'video'])
def test_tampered_saved_inputs_do_not_create_a_catalog(setup, tmp_path, fault):
    store, _, _, run = saved_run(setup, tmp_path)
    if fault == 'image':
        (run / 'part-0000/evidence/assets/a1/original.png').write_bytes(b'wrong')
    elif fault == 'classification':
        p = run / 'part-0000/alignment/editor_slide_bindings.json'; d = read(p); d['slide_evidence_sha256'] = '0' * 64; atomic(p, d)
    else:
        p = run / 'context.json'; d = read(p); d['source_video_sha256'] = '0' * 64; atomic(p, d)
    with pytest.raises((ValueError, ReviewError)):
        install(store, ITEM, run, 'a')
    assert not (store.folder(ITEM) / 'scripture-references.json').exists()


def test_reference_access_is_authenticated_and_png_drift_is_rejected(setup, tmp_path):
    store, _, _, run = saved_run(setup, tmp_path); install(store, ITEM, run, 'a')
    with pytest.raises(ReviewError): listing(store, ITEM, 'not-a-user')
    path = image_path(store, ITEM, 'e-00', 'a'); path.write_bytes(b'tampered')
    with pytest.raises(ReviewError): image_path(store, ITEM, 'e-00', 'a')


def test_missing_catalog_is_an_empty_optional_list(setup):
    store, _, _ = setup; adopted(setup)
    assert listing(store, ITEM, 'a') == {'references': []}


def test_non_scripture_exclusions_remain_excluded(setup, tmp_path):
    store, _, _, run = saved_run(setup, tmp_path)
    path = run / 'part-0000/alignment/editor_slide_bindings.json'
    data = read(path); data['bindings'][0]['category'] = 'cover_or_transition'; atomic(path, data)
    assert install(store, ITEM, run, 'a')['references'] == 0
    assert listing(store, ITEM, 'a') == {'references': []}


@pytest.mark.parametrize('fault', [None, 'snapshot', 'source', 'manuscript'])
def test_legacy_video_import_binds_verified_snapshot_identity_without_changing_text(setup, tmp_path, fault):
    """Old reviewed drafts lack a video SHA; the fresh video snapshot proves it."""
    from backend.api.sc_api.transcript_review import digest
    from backend.pipeline.slide_editor_alignment import import_bindings_to_review
    store, root, before, run = saved_run(setup, tmp_path)
    source = before['context']['source_video_sha256']
    rows, context = store.load(ITEM)
    context.pop('source_video_sha256')
    atomic(store.folder(ITEM) / 'context.json', context)
    atomic(run / 'context.json', context)
    atomic(run / 'snapshot.json', {'item': ITEM, 'source': source,
        'script': file_hash(run / 'script.json'), 'context': file_hash(run / 'context.json'),
        'version': digest(store.document_value(rows, context))})
    path = run / 'part-0000/alignment/editor_slide_bindings.json'
    decisions = read(path); decisions['context_sha256'] = file_hash(run / 'context.json'); atomic(path, decisions)
    evidence = path.parent.parent / 'evidence'
    import_bindings_to_review(evidence, path, store.folder(ITEM),
        expected_version=digest(store.document_value(rows, context)))
    if fault == 'snapshot':
        p=run/'snapshot.json';v=read(p);v['context']='0'*64;atomic(p,v)
    elif fault == 'source':
        p=run/'snapshot.json';v=read(p);v['source']='1'*64;atomic(p,v)
    elif fault == 'manuscript':
        p=root/'script_review'/f'{ITEM}.json';v=read(p);v[0]['text']+=' changed';atomic(p,v)
        p=store.folder(ITEM)/'context.json';v=read(p);v['script_sha256']=file_hash(root/'script_review'/f'{ITEM}.json');atomic(p,v)
    if fault:
        before_attempt=store.load(ITEM)
        with pytest.raises((ValueError,ReviewError)):install(store, ITEM, run, 'a')
        assert store.load(ITEM)==before_attempt
        assert not (store.folder(ITEM)/'scripture-references.json').exists()
        return
    assert install(store, ITEM, run, 'a')['references'] == 1
    after_rows, after = store.load(ITEM)
    assert after_rows == rows
    assert after['source_video_sha256'] == source
    assert after['paragraph_bindings'] == context['paragraph_bindings']
    assert after['reviews'] == context['reviews']


@pytest.mark.parametrize('fault',[None,'version','scope'])
def test_alignment_replacement_is_scoped_and_native_version_guarded(setup,tmp_path,fault):
    from backend.api.sc_api.transcript_review import digest
    from backend.pipeline.slide_editor_alignment import import_bindings_to_review
    store,root,before,run=saved_run(setup,tmp_path)
    path=run/'part-0000/alignment/editor_slide_bindings.json';evidence=path.parent.parent/'evidence'
    import_bindings_to_review(evidence,path,store.folder(ITEM),expected_version=before['version'])
    rows,ctx=store.load(ITEM)
    atomic(evidence/'snapshot.json',{'retained_source':'exact original input'})
    proof=tmp_path/'recovery.request.json'
    atomic(proof,{'schema_version':'slide-alignment-contract-rejection.v1','item':ITEM,
        'root':str(root.resolve()),'snapshot_sha256':file_hash(evidence/'snapshot.json'),
        'script_sha256':file_hash(root/'script_review'/f'{ITEM}.json'),
        'source_video_sha256':ctx['source_video_sha256'],
        'editor_version':digest(store.document_value(rows,ctx)),
        'event_ids':['e-00'] if fault!='scope' else [],'group_ids':['g-e-00']})
    changed=read(path);changed['bindings'][0]['helps_reader_understand']='qualified source placement';atomic(path,changed)
    if fault=='version':
        ctx['revision']+=1;atomic(store.folder(ITEM)/'context.json',ctx)
    prior=store.load(ITEM)
    if fault:
        with pytest.raises((ValueError,ReviewError)):
            import_bindings_to_review(evidence,path,store.folder(ITEM),expected_version=before['version'],replacement_proof=proof)
        assert store.load(ITEM)==prior
    else:
        result=import_bindings_to_review(evidence,path,store.folder(ITEM),expected_version=before['version'],replacement_proof=proof)
        assert store.load(ITEM)[0]==rows
        assert sum(g['id']=='g-e-00' for g in store.load(ITEM)[1]['groups'])==1
        assert [g for g in store.load(ITEM)[1]['groups'] if g['id']!='g-e-00']==[g for g in prior[1]['groups'] if g['id']!='g-e-00']
        assert import_bindings_to_review(evidence,path,store.folder(ITEM),expected_version=before['version'],replacement_proof=proof)==result
