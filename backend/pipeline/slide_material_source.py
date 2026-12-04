"""Storage-independent original-image event export; argument semantics belong to the consumer."""
from pathlib import Path
from urllib.parse import quote
from backend.api.sc_api.transcript_review import ReviewStore, ReviewError, digest, file_hash
from backend.pipeline.source_projection import spoken_source_rows
from backend.pipeline.slide_material_resolution import valid_resolution, consumer_markdown
from backend.pipeline.slide_change_pilot import object_sha
from backend.api.sc_api.slide_review_policy import committed_slide_imports
from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings,explanation_members,explanation_coverage
import hashlib


def build_slide_material_package(root,item,*,asset_url_prefix='/api/sc_api/review_document'):
    root=Path(root);store=ReviewStore(root)
    rows,context=store.load(item)
    visible={str(p['index']):p for p in spoken_source_rows(rows)}
    imports=committed_slide_imports(store,item)
    statuses=store.slide_review_status(item,rows,context,committed_imports=imports)
    explanations=resolve_explanation_bindings(item,rows,context,imports)
    version=digest(store.document_value(rows,context))
    events=[];pending=[];excluded=[]
    source_holds=(context.get('timing_quality') or {}).get('source_holds') or {}
    for group in context['groups']:
        anchor=group.get('before_paragraph_id')
        for sid in group['member_ids']:
            occ=context['occurrences'][sid];aid=occ['asset_id'];asset=context['visual_assets'][aid]
            identity={'item':item,'event_id':sid,'group_id':group['id'],'asset_id':aid,
                      'source_version':version}
            if group.get('hidden'):
                excluded.append({**identity,'status':'excluded','reason':group.get('reason','')});continue
            material=asset.get('source_material')
            if (material and material.get('human_review') and not valid_resolution(asset)) or statuses[group['id']]['status']=='requires_review':
                pending.append({**identity,'status':'pending_human' if material and material.get('human_review') else 'pending_source_validation'});continue
            path=(root/asset['image']).resolve()
            if not path.is_relative_to(root.resolve()) or file_hash(path)!=asset['image_sha256']:
                raise ReviewError(409,'投影片原圖來源版本不一致')
            material=asset.get('source_material')
            if material and material['image_sha256']!=asset['image_sha256']:
                raise ReviewError(409,'投影片轉錄與原圖版本不一致')
            final_markdown=consumer_markdown(asset) if material else None
            paragraph=visible.get(str(anchor))
            binding=context['paragraph_bindings'].get(str(anchor),{})
            explanation=explanations.get(sid)
            edges=explanation_members(explanation)
            held=[b['paragraph_id'] for b in edges if b['paragraph_id'] in source_holds]
            layout_anchor={'paragraph_id':str(anchor),'text':paragraph['text'],
                'text_sha256':hashlib.sha256(paragraph['text'].encode()).hexdigest(),
                'start_ms':binding.get('start_ms'),'end_ms':binding.get('end_ms'),
                'role':'layout_anchor_only'} if paragraph else None
            events.append({'item':item,'event_id':sid,'group_id':group['id'],'asset_id':aid,
                'source_video_sha256':context.get('source_video_sha256'),
                'image_sha256':asset['image_sha256'],'time_ms':occ.get('time_ms'),
                'capture_ms':occ.get('capture_ms',occ.get('time_ms')),
                'before_paragraph_id':anchor,
                'layout_anchor':layout_anchor,
                'explanation_status':'withheld_source' if held else 'aligned_candidate' if explanation else 'unbound',
                'source_hold':{pid:source_holds[pid] for pid in held} if held else None,
                'explanation_binding':explanation,
                'paragraph_bindings':[{'paragraph_id':b['paragraph_id'],'text':visible[b['paragraph_id']]['text'],
                    'text_sha256':b['text_sha256'],'start_ms':b['start_ms'],
                    'end_ms':b['end_ms'],'role':'aligned_paragraph_candidate',
                    'reason':b['reason'],'provenance':b['provenance']} for b in edges if b['paragraph_id'] not in source_holds],
                'explanation_coverage':explanation_coverage(explanation,rows),
                'png_asset':{'href':f'{asset_url_prefix}/{quote(item,safe="")}/assets/{aid}',
                    'mime_type':'image/png','sha256':asset['image_sha256'],
                    'width':asset['width'],'height':asset['height']},
                'kind':material['kind'] if material else 'legacy',
                'input_form':('reviewed_markdown' if final_markdown is not None else 'original_png'),
                'markdown':{'text':final_markdown,'sha256':hashlib.sha256(final_markdown.encode()).hexdigest()} if final_markdown is not None else None,
                'uncertainties':[],
                'human_review':None,
                'human_resolution':asset.get('manual_resolution'),
                'review_status':statuses[group['id']],
                'hidden':group['hidden'],'reason':group.get('reason',''),
                'provenance':material.get('provenance') if material else {'legacy':True},
                'material_sha256':object_sha(material) if material else None,
                'alignment_provenance':[b['provenance'] for b in edges] if len(edges)>1 else edges[0]['provenance'] if edges else None})
    return {'schema_version':'slide-source-package.v1','item':item,
            'hash_scheme':{'structured':'sha256-canonical-json-utf8','text':'sha256-utf8','image':'sha256-bytes','editor_version':'native-review-document-version'},
            'editor_version':version,
            'stats':{'event_count':len(events)+len(pending)+len(excluded),'admitted_event_count':len(events),
                     'pending_event_count':len(pending),'excluded_event_count':len(excluded),
                     'explanation_bound_count':sum(e.get('explanation_binding') is not None for e in events),
                     'explanation_unbound_count':sum(e.get('explanation_binding') is None for e in events),
                     'explanation_edge_count':sum(len(e['paragraph_bindings']) for e in events),
                     'multi_paragraph_evaluated_count':sum(e['explanation_coverage']=='multi_paragraph_evaluated' for e in events),
                     'layout_anchor_count':sum(e['layout_anchor'] is not None for e in events)},
            'events':events,'events_sha256':object_sha(events),'pending_events':pending,'excluded_events':excluded}

