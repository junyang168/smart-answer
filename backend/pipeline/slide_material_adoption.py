"""Adopt completed PNG/Markdown materials onto the same existing Editor events."""
import copy
from pathlib import Path
from backend.api.sc_api.transcript_review import ReviewStore,digest,file_hash
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings
from backend.pipeline.slide_change_pilot import read_json,object_sha
from backend.pipeline.original_slide_extraction import validate_markdown


def adopt_materials(root,item,evidence_path,*,expected_version,evidence_sha256,evaluation_path,evaluation_sha256,asset_root=None):
    """Metadata-only, SHA/CAS-bound delivery. Preserve spoken/publication bytes and placement."""
    root=Path(root);evidence_path=Path(evidence_path);evaluation_path=Path(evaluation_path)
    asset_root=Path(asset_root) if asset_root is not None else evidence_path.parent
    if file_hash(evidence_path)!=evidence_sha256 or file_hash(evaluation_path)!=evaluation_sha256:
        raise ValueError('Slide material delivery SHA changed')
    evidence=read_json(evidence_path);evaluation=read_json(evaluation_path)
    if (evaluation.get('semantic_result')!='pass'
            or evaluation.get('final_evidence_sha256')!=evidence_sha256
            or evaluation.get('argument_errors')!=0 or evaluation.get('pending_human')):
        raise ValueError('Slide material evaluation is incomplete or unresolved')
    assets={a['asset_id']:a for a in evidence['assets']}
    occurrences={o['event_id']:o for o in evidence['occurrences']}
    if len(assets)!=len(evidence['assets']) or len(occurrences)!=len(evidence['occurrences']):
        raise ValueError('Duplicate slide delivery identity')
    store=ReviewStore(root);actor='slide_material_delivery'
    operation='adopt-slide-materials-'+evidence_sha256[:16]+'-'+expected_version[:16]
    request={'operation_id':operation,'version':expected_version,'evidence_sha256':evidence_sha256,
             'evaluation_sha256':evaluation_sha256}
    with store.lock(item):
        rows,c=store.load(item)
        request['operations']=[{'kind':'attach_visual_slides','id':g['id']} for g in c['groups']
                               if any(sid in occurrences for sid in g['member_ids'])]
        prior=store.receipt(item,operation,actor,request)
        if prior:return prior
        store.version(rows,c,expected_version)
        if set(occurrences)!=set(c['occurrences']):raise ValueError('Delivery does not match existing Editor events')
        if evidence.get('source_video_sha256')!=c.get('source_video_sha256'):
            raise ValueError('Delivery video identity differs from Editor')
        explanations=resolve_explanation_bindings(item,rows,c,committed_slide_imports(store,item))
        if set(explanations)!=set(occurrences):raise ValueError('Existing explanation bindings are incomplete')
        updated=copy.deepcopy(c)
        seen=set()
        for sid,event in occurrences.items():
            current=c['occurrences'][sid];target=c['visual_assets'][current['asset_id']]
            source=assets[event['asset_id']];material=source['source_material'];sha=source['image_sha256']
            if (target['image_sha256']!=sha or material.get('image_sha256')!=sha
                    or current.get('time_ms')!=event.get('time_ms')
                    or current.get('capture_ms',current.get('time_ms'))!=event.get('capture_ms',event.get('time_ms'))
                    or file_hash(root/target['image'])!=sha
                    or file_hash(asset_root/source['original_image'])!=sha):
                raise ValueError('Existing slide image or event changed')
            if target.get('source_material') or target.get('manual_resolution'):
                raise ValueError('Existing native materials cannot be overwritten')
            if material.get('human_review') or any(u.get('impact') in ('content','unknown') for u in material.get('uncertainties',[])):
                raise ValueError('Unresolved slide material is not eligible for this delivery')
            if material.get('schema_version')!='slide-source-material.v1':raise ValueError('Unsupported slide material')
            required={'classify','draft','review'} if material.get('kind')=='text' else {'classify'}
            provenance=material.get('provenance',{})
            if not required.issubset(provenance) or not all(isinstance(p,dict) and p.get('model')=='gpt-6.1-sol' and p.get('transport')=='codex_subscription'
                       for p in provenance.values()):
                raise ValueError('Slide materials require Sol subscription provenance')
            markdown=material.get('markdown')
            if material.get('kind')=='text':
                if (not markdown or not isinstance(markdown.get('verified'),str) or not markdown['verified'].strip()
                        or object_sha(markdown.get('draft'))!=markdown.get('draft_sha256')
                        or object_sha(markdown.get('reviewed'))!=markdown.get('reviewed_sha256')
                        or object_sha(markdown.get('verified'))!=markdown.get('verified_sha256')):
                    raise ValueError('Reviewed Markdown hashes changed')
                validate_markdown(markdown['verified'])
            elif material.get('kind')!='diagram' or markdown is not None:
                raise ValueError('Unsupported slide input form')
            aid=current['asset_id']
            if aid in seen and updated['visual_assets'][aid]['source_material']!=material:
                raise ValueError('Repeated image has conflicting materials')
            seen.add(aid)
            updated['visual_assets'][aid]['source_material']=copy.deepcopy(material)
            updated['visual_assets'][aid]['source_material_sha256']=object_sha(material)
            updated['occurrences'][sid]['explanation_binding']=copy.deepcopy(explanations[sid])
        # The import commit writes only versioned context/history, never script_review.
        return store.commit(item,actor,operation,request,rows,updated,'import_slide_bindings')
