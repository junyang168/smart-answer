"""PNG-first production path, sharing the existing snapshot, alignment and Editor import."""
from pathlib import Path
import math
import shutil
import subprocess
from backend.pipeline.slide_change_pilot import sample_and_detect, save_json, read_json, file_sha
from backend.pipeline.media_operations import classify_slides
from backend.pipeline.original_slide_extraction import extract_originals, POLICY
from backend.pipeline import slide_editor_alignment as alignment


def align_part(part, out, timeline, *, qualify_legacy=False):
    """Keep accepted answers; repair unbound occurrences once with the complete lecture.

    Both passes share the original calls directory and its unchanged 20-call/$2
    reservation cap. The initial decisions and every raw answer remain immutable.
    """
    folder=part/'alignment'; path=folder/'editor_slide_bindings.json'
    initial=folder/'initial_editor_slide_bindings.json'
    repair=folder/'unbound_repair.json'
    evidence=part/'evidence/slide_evidence.json'
    expected={'slide_evidence_sha256':file_sha(evidence),
              'transcript_sha256':file_sha(out/'script.json'),
              'context_sha256':file_sha(out/'context.json')}
    if qualify_legacy:
        qualified=folder/'complete_context_alignment.json'
        parent=folder/'before_complete_context_alignment.json'
        intent_path=folder/'complete_context_alignment.request.json'
        if qualified.exists():
            result=read_json(qualified)
            if any(result.get(k)!=v for k,v in expected.items()):raise ValueError('Qualified alignment source drift')
            save_json(path,result)
            return result
        if not parent.exists():shutil.copyfile(path,parent)
        events=[o['event_id'] for o in read_json(evidence)['occurrences']]
        intent={**expected,'parent_sha256':file_sha(parent),'event_ids':events,
                'normal_budget_usd':2.0,'engineering_additional_calls':1,
                'engineering_additional_reserved_usd':0.2}
        if intent_path.exists() and read_json(intent_path)!=intent:raise ValueError('Qualification scope changed')
        if not intent_path.exists():save_json(intent_path,intent)
        try:
            result=alignment.align_and_filter_important_slides(part/'evidence',out/'script.json',folder,
                context_path=out/'context.json',provider='openai',event_ids=events,
                occurrence_timeline=timeline,batch_size=len(events),budget_usd=2.0+0.2)
        except BaseException:
            shutil.copyfile(parent,path)
            raise
        result['complete_context_qualification']={'parent_sha256':file_sha(parent),'intent_sha256':file_sha(intent_path)}
        save_json(qualified,result);save_json(path,result)
        return result
    if not path.exists():
        event_ids=[o['event_id'] for o in read_json(evidence)['occurrences']]
        alignment.align_and_filter_important_slides(part/'evidence',out/'script.json',folder,
            context_path=out/'context.json',provider='openai',event_ids=event_ids,
            occurrence_timeline=timeline,batch_size=len(event_ids))
    current=read_json(path)
    if any(current.get(k)!=v for k,v in expected.items()):
        raise ValueError('Saved alignment source changed')
    if current.get('unbound_repair'):
        proof=current['unbound_repair']
        if file_sha(initial)!=proof['initial_sha256'] or file_sha(repair)!=proof['repair_sha256']:
            raise ValueError('Saved alignment repair proof changed')
        return current
    if not initial.exists():shutil.copyfile(path,initial)
    prior=read_json(initial)
    if any(prior.get(k)!=v for k,v in expected.items()):raise ValueError('Initial alignment source changed')
    pending=[b['event_id'] for b in prior['bindings'] if b['important'] and b['aligned_paragraph_id'] is None]
    if not pending:return prior
    if repair.exists():
        fixed=read_json(repair)
        if any(fixed.get(k)!=v for k,v in expected.items()):raise ValueError('Repair alignment source changed')
    else:
        try:
            fixed=alignment.align_and_filter_important_slides(part/'evidence',out/'script.json',folder,
                context_path=out/'context.json',provider='openai',event_ids=pending,
                occurrence_timeline=timeline,batch_size=len(pending))
        except BaseException:
            shutil.copyfile(initial,path)
            raise
        save_json(repair,fixed)
    replacements={b['event_id']:b for b in fixed['bindings']}
    if set(replacements)!=set(pending):raise ValueError('Unbound repair changed its scope')
    merged={**prior,'bindings':[replacements.get(b['event_id'],b) for b in prior['bindings']],
            'unbound_repair':{'initial_sha256':file_sha(initial),'repair_sha256':file_sha(repair),
                             'event_ids':pending,'prompt_version':fixed['prompt_version']}}
    merged['important_count']=sum(b['important'] for b in merged['bindings'])
    save_json(path,merged)
    return merged


def produce(video, out, source):
    duration=float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration',
        '-of','default=nw=1:nk=1',str(video)],text=True))
    sample_and_detect(video,out/'slides',start_ms=0,end_ms=math.ceil(duration*1000),include_initial=True)
    save_json(out/'master.json',{'source_sha256':source})
    report=classify_slides(out,provider='openai')
    all_rows=[]
    for e in report['events']:
        path=out/'slides'/e['slide_image']
        all_rows.append({'event_id':e['id'],'path':str(path.resolve()),'image_sha256':e['slide_sha256'],
                         'time_ms':e['time_ms'],'capture_ms':e['capture_ms'],'kind':e['kind']})
    evidence_root=out/'original-evidence'
    evidence=extract_originals(all_rows,evidence_root,source_video_sha256=source,
                              max_calls=3*math.ceil(len(all_rows)/3),budget_usd=20)
    asset_map={a['asset_id']:a for a in evidence['assets']}
    for start in range(0,len(all_rows),18):
        part=out/f'part-{start//18:04d}'
        rows=all_rows[start:start+18];ids={r['event_id'] for r in rows}
        occurrences=[o for o in evidence['occurrences'] if o['event_id'] in ids]
        needed={o['asset_id'] for o in occurrences}
        part_evidence={**evidence,'occurrences':occurrences,'assets':[
            {**asset_map[aid],'original_image':str((evidence_root/asset_map[aid]['original_image']).resolve())}
            for aid in asset_map if aid in needed]}
        save_json(part/'report.json',{'source_sha256':source,'events':rows})
        save_json(part/'evidence/slide_evidence.json',part_evidence)
        align_part(part,out,evidence['occurrences'],
                   qualify_legacy=(out.parent/'alignment-contract-rejection.request.json').exists())


def assemble(run,snap,out):
    """Replay exact saved materials and decisions. No SVG renderer or fidelity-model calls."""
    paragraph_ids=read_json(out/'context.json')['paragraph_bindings']
    from backend.pipeline.source_projection import spoken_source_rows
    from backend.pipeline.slide_explanation_bindings import make_explanation_binding
    script=read_json(out/'script.json')
    spoken={str(p['index']):p for p in spoken_source_rows(script.get('script',[]) if isinstance(script,dict) else script)}
    selected=[];occurrences=[];assets={};reports=[];seen=set()
    for part in sorted(run.glob('part-*')):
        evidence=read_json(part/'evidence/slide_evidence.json')
        if evidence['source_video_sha256']!=snap['source'] or evidence.get('policy')!=POLICY:
            raise ValueError('Saved PNG material belongs to another source or policy')
        decisions=read_json(part/'alignment/editor_slide_bindings.json')
        if decisions['slide_evidence_sha256']!=file_sha(part/'evidence/slide_evidence.json'):
            raise ValueError('PNG alignment material changed')
        if decisions['transcript_sha256']!=file_sha(out/'script.json'):
            raise ValueError('PNG alignment transcript changed')
        if decisions.get('context_sha256')!=file_sha(out/'context.json'):
            raise ValueError('PNG alignment context or timeline changed')
        by_id={o['event_id']:o for o in evidence['occurrences']}
        source_assets={a['asset_id']:a for a in evidence['assets']}
        for b in decisions['bindings']:
            sid=b['event_id']
            if sid in seen:raise ValueError('Duplicate original slide event')
            seen.add(sid);occ=by_id[sid];a=source_assets[b['asset_id']]
            if b['asset_id']!=occ['asset_id']:raise ValueError('PNG alignment asset mismatch')
            reason=b['category']
            if b['important'] and (b.get('aligned_paragraph_id') not in paragraph_ids or not b.get('helps_reader_understand')):
                reason='missing placement'
            elif b['important']:
                path=part/'evidence'/a['original_image']
                if file_sha(path)!=a['image_sha256']:raise ValueError('Saved PNG bytes changed')
                dest=out/'assets'/a['asset_id']/'original.png';dest.parent.mkdir(parents=True,exist_ok=True)
                if dest.exists() and file_sha(dest)!=a['image_sha256']:
                    raise ValueError('Existing PNG assembly asset changed')
                if not dest.exists():shutil.copyfile(path,dest)
                asset={**a,'original_image':str(dest.relative_to(out))}
                prior=assets.get(a['asset_id'])
                if prior is not None and prior!=asset:raise ValueError('Same PNG has conflicting reviewed materials')
                assets[a['asset_id']]=asset
                explanation=b.get('explanation_binding')
                pid=b['aligned_paragraph_id']
                if not explanation and pid in spoken:
                    explanation=make_explanation_binding(None,occ,a,pid,spoken[pid]['text'],paragraph_ids[pid],
                        b['helps_reader_understand'],{'basis':'saved_model_alignment',
                            'alignment_sha256':file_sha(part/'alignment/editor_slide_bindings.json'),
                            'transcript_sha256':decisions['transcript_sha256'],
                            'context_sha256':decisions['context_sha256'],
                            'slide_evidence_sha256':decisions['slide_evidence_sha256']})
                selected.append({**b,'time_ms':occ['time_ms'],'capture_ms':occ['capture_ms'],
                                 'original_image':asset['original_image'],'source_role':'visual_source_candidate',
                                 'alignment_provenance':{'transcript_sha256':decisions['transcript_sha256'],
                                     'slide_evidence_sha256':decisions['slide_evidence_sha256'],
                                     'paragraph_id':b['aligned_paragraph_id']},
                                 **({'explanation_binding':explanation} if explanation else {})})
                occurrences.append(occ);reason='attached'
            reports.append({'event_id':sid,'time_ms':occ['time_ms'],'capture_ms':occ['capture_ms'],
                            'reason':reason,'paragraph':b.get('aligned_paragraph_id'),
                            'cross_channel_notes':b.get('cross_channel_notes',''),
                            'human_review_required':reason=='attached' and bool(a.get('source_material',{}).get('human_review')),
                            'helps_reader_understand':b.get('helps_reader_understand','')})
        if {b['event_id'] for b in decisions['bindings']}!=set(by_id):
            raise ValueError('Original slide event coverage incomplete')
    if not seen:raise ValueError('No saved original slide events')
    save_json(out/'slide_evidence.json',{'schema_version':'original-slide-evidence.v1','policy':POLICY,
        'source_video_sha256':snap['source'],'assets':list(assets.values()),'occurrences':occurrences})
    save_json(out/'editor_slide_bindings.json',{'bindings':selected})
    save_json(out/'report.json',{'policy':POLICY,'events':reports,'selected':len(selected)})
    return len(selected)
