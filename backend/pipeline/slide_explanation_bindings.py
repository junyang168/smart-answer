"""Preserve evaluated lecture alignment separately from mutable display placement."""
import hashlib
from backend.pipeline.source_projection import spoken_source_rows


def text_sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _valid_provenance(value):
    if not isinstance(value,dict):return False
    fields={'model_alignment':('request_sha256','response_sha256','transcript_sha256','slide_evidence_sha256'),
            'saved_model_alignment':('alignment_sha256','transcript_sha256','context_sha256','slide_evidence_sha256'),
            'committed_legacy_alignment_import':('snapshot_sha256','operation_sha256'),
            'reviewed_transcript_revision':('certificate_sha256','prior_binding_sha256','postimage_sha256'),
            'deterministic_speaker_label_normalization':('certificate_sha256','prior_binding_sha256','postimage_sha256')}.get(value.get('basis'))
    return bool(fields and all(isinstance(value.get(k),str) and len(value[k])==64
        and all(c in '0123456789abcdef' for c in value[k]) for k in fields))


def make_explanation_binding(item,event,asset,paragraph_id,text,timing,reason,provenance):
    return {'schema_version':'slide-explanation-binding.v1','item':item,
            'event_id':event['event_id'],'image_sha256':asset['image_sha256'],
            'time_ms':event.get('time_ms'),'capture_ms':event.get('capture_ms',event.get('time_ms')),
            'paragraph_id':str(paragraph_id),'text_sha256':text_sha(text),
            'start_ms':timing.get('start_ms'),'end_ms':timing.get('end_ms'),
            'reason':reason,'provenance':provenance}


def valid_explanation_binding(binding,item,sid,occ,asset,visible,timings):
    if not isinstance(binding,dict):return False
    pid=binding.get('paragraph_id');paragraph=visible.get(pid);timing=timings.get(pid,{})
    return bool(binding.get('schema_version')=='slide-explanation-binding.v1'
        and binding.get('item')==item and binding.get('event_id')==sid
        and binding.get('image_sha256')==asset.get('image_sha256')
        and binding.get('time_ms')==occ.get('time_ms')
        and binding.get('capture_ms')==occ.get('capture_ms',occ.get('time_ms'))
        and paragraph and binding.get('text_sha256')==text_sha(paragraph['text'])
        and binding.get('start_ms')==timing.get('start_ms')
        and binding.get('end_ms')==timing.get('end_ms')
        and isinstance(binding.get('reason'),str) and binding['reason'].strip()
        and _valid_provenance(binding.get('provenance')))


def resolve_explanation_bindings(item,rows,context,committed_imports):
    """Recover old aligned_paragraph_id from its import snapshot, never today's anchor."""
    visible={str(p['index']):p for p in spoken_source_rows(rows)}
    timings=context['paragraph_bindings'];resolved={}
    explicit={sid for sid,occ in context['occurrences'].items() if 'explanation_binding' in occ}
    for record in committed_imports:
        snapshot=record['snapshot'];old=snapshot['context']
        imported={t['id'] for t in snapshot.get('change_targets',[]) if t.get('kind') in ('attach_visual_slides','preserve_visual_slides','preserve_slide_explanations')}
        old_visible={str(p['index']):p for p in spoken_source_rows(snapshot['script'])}
        for group in old['groups']:
            if group['id'] not in imported or group.get('hidden'):continue
            pid=str(group.get('before_paragraph_id'));paragraph=old_visible.get(pid)
            reason=group.get('reason')
            if not paragraph or not isinstance(reason,str) or not reason.strip():continue
            for sid in group['member_ids']:
                if sid in resolved or sid not in context['occurrences']:continue
                original_occ=old['occurrences'][sid];original_asset=old['visual_assets'][original_occ['asset_id']]
                occ=context['occurrences'][sid];asset=context['visual_assets'][occ['asset_id']]
                if sid in explicit:
                    binding=occ['explanation_binding']
                    if (original_occ.get('explanation_binding')==binding
                            and valid_explanation_binding(binding,item,sid,occ,asset,visible,timings)):
                        resolved[sid]=binding
                    continue
                # Native PNG imports require explicit alignment proof. Merely importing a
                # Markdown page at a layout anchor must never create semantic alignment.
                if record['snapshot'].get('kind')!='import_slide_bindings' or original_asset.get('source_material'):continue
                binding=make_explanation_binding(item,{'event_id':sid,**original_occ},original_asset,pid,
                    paragraph['text'],old['paragraph_bindings'].get(pid,{}),reason,
                    {'basis':'committed_legacy_alignment_import','revision':snapshot['revision'],
                     'snapshot_sha256':record['snapshot_sha256'],'operation_id':record['operation_id'],
                     'operation_sha256':record['operation_sha256']})
                if valid_explanation_binding(binding,item,sid,occ,asset,visible,timings):resolved[sid]=binding
    return resolved
