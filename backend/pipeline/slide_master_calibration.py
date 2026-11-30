"""One owner-keyed spelling-master regression round, using the common Sol runner."""
import argparse
import fcntl
import json
import os
from pathlib import Path
from backend.pipeline.slide_change_pilot import read_json, file_sha, object_sha
from backend.pipeline import transcript_slide_refinement as flow
from backend.pipeline.transcript_correction_contract import packet, validate, postimage, SCHEMA, REVIEW_SCHEMA, review_validate, reviewed_answer
from backend.pipeline.slide_transcript_prompt_calibration import grade, summary

POLICY = flow.CANDIDATE_POLICY
PROMPT_PATH = flow.CANDIDATE_PROMPT_PATH
REVIEW = flow.REVIEW_V6
MAX_CALLS = 48
BUDGET = 7.50


def check_inputs(out):
    data=read_json(out/'input.json');key=read_json(out/'key-draft.json');approval=read_json(out/'key-approved.json')
    if (approval.get('status')!='owner_confirmed'
            or approval['source_input_sha256']!=file_sha(out/'input.json')
            or approval['approved_draft_sha256']!=file_sha(out/'key-draft.json')
            or key['input_sha256']!=file_sha(out/'input.json')):
        raise ValueError('Exact owner-approved Key required')
    if data['audio_inputs'] or data['production_writes'] or len(data['cases'])!=24:
        raise ValueError('Only the frozen 24 text/PNG cases are authorized')
    authority_path=out/'round-authority.json'
    if authority_path.exists():
        authority=read_json(authority_path);parent=Path(authority['parent_root']).resolve()
        if (authority.get('scope')!='one_round' or not authority.get('owner_instruction')
                or not out.resolve().is_relative_to(parent/'rounds')
                or authority['parent_receipt_sha256']!=file_sha(parent/'receipt.json')
                or authority['parent_key_approval_sha256']!=file_sha(parent/'key-approved.json')
                or file_sha(out/'input.json')!=file_sha(parent/'input.json')
                or file_sha(out/'key-draft.json')!=file_sha(parent/'key-draft.json')):
            raise ValueError('Follow-up round authority or original Key changed')
        previous=Path(authority.get('previous_round',str(parent))).resolve()
        if previous!=parent and not previous.is_relative_to(parent/'rounds'):raise ValueError('Invalid prior round')
        if authority.get('previous_round_receipt_sha256') and authority['previous_round_receipt_sha256']!=file_sha(previous/'receipt.json'):
            raise ValueError('Previous round receipt changed')
        states=[read_json(p)['status'] for p in (previous/'model/calls').glob('*/state.json')]
        if not states or any(state!='complete' for state in states):
            raise ValueError('Follow-up cannot bypass unresolved parent calls')
    keys={k['case_id']:k for k in key['cases']}
    if len(keys)!=24 or len({c['id'] for c in data['cases']})!=24:raise ValueError('Duplicate/missing case')
    for case in data['cases']:
        if object_sha(case)!=keys[case['id']]['source_case_sha256']:raise ValueError('Case drift')
        for event in case['events']:
            if file_sha(Path(event['local_png']))!=event['image_sha256']:raise ValueError('PNG drift')
    return data,keys


def baseline(out,data,keys,source):
    results=[]
    for case in data['cases']:
        if case['split']=='controlled':continue
        saved=source/'cases'/(case['id']+'.json');record=read_json(saved)
        flow.verify_case_record(record)
        if packet(record['case'])!=packet(case):raise ValueError('Baseline packet differs')
        results.append({'id':case['id'],'source_path':str(saved),'source_sha256':file_sha(saved),
                        'grade':grade(record['generation']['raw']['answer'],case,keys[case['id']])})
    result={'results':results,'summary':summary(results),'controlled_baseline':'unavailable; no new v1 calls'}
    flow.immutable(out/'baseline-regraded.json',result)
    return result


def eligible_answer(record):
    edits,questions=flow.verify_case_record(record)
    fields=('old','occurrence','reason','slide_event_ids')
    return {'proposals':[{k:e[k] for k in (*fields,'new')} for e in edits],
            'issues':[{k:q[k] for k in fields} for q in questions]}


def grade_saved(out):
    out=Path(out).resolve();data,keys=check_inputs(out);generated=[];eligible=[];withheld=[]
    for case in data['cases']:
        record=read_json(out/'cases'/(case['id']+'.json'))
        if record['case']!=case:raise ValueError('Saved case changed')
        flow.verify_case_record(record)
        generated.append({'id':case['id'],'split':case['split'],
            'grade':grade(record['generation']['raw']['answer'],case,keys[case['id']])})
        final=eligible_answer(record)
        eligible.append({'id':case['id'],'split':case['split'],'grade':grade(final,case,keys[case['id']])})
        a=validate(record['generation']['raw']['answer'],case)
        if a['proposals'] and not final['proposals']:withheld.append(case['id'])
    report={'generated':summary(generated),'eligible':summary(eligible),
        'results':eligible,'withheld_paragraphs':withheld,'production_writes':0,'new_model_calls':0,
        'source_receipt_sha256':file_sha(out/'receipt.json'),
        'grading_policy':'actual-whole-paragraph-write-set.v1',
        'original_scoring_limitation':('Original review-report graded approved subsets; this audit applies the unchanged production all-or-none paragraph rule.' if read_json(out/'receipt.json')['policy']=='slide-transcript-refinement.v2' else None)}
    report['adoption_passed']=all(report[phase]['missing']==report[phase]['extra']==report[phase]['ambiguities_missing']==report[phase]['unnecessary_human']==report[phase]['clean_corrupted']==report[phase]['ambiguity_edits']==0 for phase in ('generated','eligible'))
    flow.immutable(out/'audit-report.json',report);return report


def reused_generation(source,case):
    proof=read_json(Path(source)/'generations'/(case['id']+'.json'))
    flow.verify_model_proof(proof);flow.record_policy({'generation':proof,'review':None});request=proof['request']
    if (request['prompt']!=PROMPT_PATH.read_text() or request['schema']!=SCHEMA
            or request['payload']!=packet(case)
            or request['image_sha256s']!=[e['image_sha256'] for e in case['events']]):
        raise ValueError('Saved generation is not the exact unchanged input/prompt')
    validate(proof['raw']['answer'],case)
    return {**proof,'reused_from':str(Path(source)/'generations'/(case['id']+'.json'))}


def run(out,database_url,source,generation_reuse=None):
    from backend.pipeline.media_batch.store import Store, key as task_key
    out=Path(out).resolve();source=Path(source).resolve();data,keys=check_inputs(out)
    reused={}
    if generation_reuse:
        generation_reuse=Path(generation_reuse).resolve()
        if file_sha(out/'input.json')!=file_sha(generation_reuse/'input.json') or file_sha(out/'key-draft.json')!=file_sha(generation_reuse/'key-draft.json'):
            raise ValueError('Generation reuse requires identical signed inputs and Key')
        reused={c['id']:reused_generation(generation_reuse,c) for c in data['cases']}
    os.environ['MEDIA_BATCH_DATABASE_URL']=database_url;store=Store(database_url)
    with (out/'calibration.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with store.connection() as conn:
            capacity=conn.execute("SELECT config->>'capacity_root' root FROM media_ingest.batches LIMIT 1").fetchone()['root']
            rec=conn.execute('SELECT id FROM media_ingest.recordings WHERE item=%s',(data['item'],)).fetchone()
        paths=[Path(__file__),Path(flow.__file__),PROMPT_PATH,
               Path('backend/pipeline/transcript_correction_contract.py'),
               Path('backend/pipeline/slide_transcript_prompt_calibration.py'),
               Path('backend/pipeline/slide_transcript_edit_grading.py'),
               Path('backend/pipeline/slide_pilot_models.py'),Path('backend/pipeline/codex_subscription_client.py'),
               Path('backend/pipeline/media_model_calls.py')]
        cfg={'pipeline':'slide-master-calibration.v1','capacity_root':capacity,'max_calls':MAX_CALLS,'budget_usd':BUDGET,
             'artifact_root':str(out),'round_authority_sha256':file_sha(out/'round-authority.json'),'input_sha256':file_sha(out/'input.json'),'key_sha256':file_sha(out/'key-approved.json'),
             'source':str(source),'generation_reuse':str(generation_reuse) if generation_reuse else None,
             'reused_proof_sha256s':{cid:object_sha(p) for cid,p in reused.items()},'code_sha256s':{p.name:file_sha(p) for p in paths},
             'prompt_sha256':file_sha(PROMPT_PATH),'review_prompt_sha256':object_sha(REVIEW)}
        flow.immutable(out/'intent.json',cfg)
        flow.immutable(out/'prompts.json',{'generation':PROMPT_PATH.read_text(),'review':REVIEW})
        for path in paths:
            dest=out/'runtime'/path.name;dest.parent.mkdir(exist_ok=True)
            if dest.exists() and file_sha(dest)!=file_sha(path):raise ValueError('Runtime drift')
            if not dest.exists():dest.write_bytes(path.read_bytes())
        old=baseline(out,data,keys,source)
        if (out/'receipt.json').exists():return read_json(out/'receipt.json')
        batch=store.batch(cfg)
        with store.connection() as conn:
            tid=store.task(conn,batch,rec['id'],'slide_master_calibration','one-round',task_key(cfg),{'item':data['item'],'out':str(out)})
        job=store.claim(batch,'slide-master-calibration-'+str(os.getpid()))
        if not job or job['id']!=tid:raise ValueError('Task not runnable; inspect saved task, never reset it')
        (out/'leases').mkdir(exist_ok=True)
        with (out/'leases'/tid).open('a') as lease:
            fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
            os.environ['MEDIA_BATCH_CONTEXT']=json.dumps({'batch':batch,'task':tid,'capacity_root':capacity,
                'progress_path':str(out/'progress.json'),'inherited_fds':[lease.fileno()]})
            try:
                generated=[];reviewed=[]
                for stage in ('generate','review'):
                    for i,case in enumerate(data['cases']):
                        path=out/'cases'/(case['id']+'.json');generation_path=out/'generations'/(case['id']+'.json')
                        if stage=='generate':
                            proof=reused.get(case['id']) or flow.model_call(out,case,PROMPT_PATH.read_text(),SCHEMA,'generate',packet(case),MAX_CALLS,BUDGET,policy=POLICY)
                            flow.immutable(generation_path,proof)
                            answer=validate(proof['raw']['answer'],case)
                            generated.append({'id':case['id'],'split':case['split'],'grade':grade(proof['raw']['answer'],case,keys[case['id']])})
                        else:
                            proof=read_json(generation_path);answer=validate(proof['raw']['answer'],case);review=None
                            if answer['proposals'] or answer['issues']:
                                after=postimage(case['target_paragraph']['text'],answer['proposals'])
                                payload={**packet(case),'candidate':answer,'postimage':after,'postimage_sha256':flow.text_sha(after)}
                                review=flow.model_call(out,case,REVIEW,REVIEW_SCHEMA,'review',payload,MAX_CALLS,BUDGET,policy=POLICY)
                                review_validate(review['raw']['answer'],answer,case['target_paragraph']['text'])
                            record={'policy':POLICY,'case':case,'generation':proof,'review':review};flow.verify_case_record(record);flow.immutable(path,record)
                            final=eligible_answer(record)
                            reviewed.append({'id':case['id'],'split':case['split'],'grade':grade(final,case,keys[case['id']])})
                        store.update(job,progress={'stage':stage,'completed':i+1,'total':24})
                        print(json.dumps({'stage':stage,'case':case['id'],'completed':i+1,'total':24}),flush=True)
                    flow.immutable(out/(stage+'-report.json'),{'results':generated if stage=='generate' else reviewed,
                        'summary':summary(generated if stage=='generate' else reviewed)})
                report={'batch':batch,'policy':POLICY,'baseline_real':old['summary'],
                    'generated':summary(generated),'reviewed':summary(reviewed),
                    'production_writes':0,'audio_inputs':0,'reused_generation_count':len(reused),'model_calls':len(list((out/'model/calls').glob('*/state.json')))}
                flow.immutable(out/'receipt.json',report);store.update(job,state='complete',result=report);return report
            except BaseException as error:
                with store.connection() as conn:
                    unknown=conn.execute("SELECT 1 FROM media_ingest.calls WHERE task=%s AND state='unknown'",(tid,)).fetchone()
                store.update(job,state='unknown_outcome' if unknown else 'failed',error=str(error));raise
            finally:os.environ.pop('MEDIA_BATCH_CONTEXT',None)


if __name__=='__main__':
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[2]/'.env');load_dotenv(Path(__file__).resolve().parents[1]/'.env')
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',required=True,type=Path)
    p.add_argument('--source-records',type=Path);p.add_argument('--database-url');p.add_argument('--grade-saved',action='store_true');p.add_argument('--reuse-generations',type=Path)
    args=p.parse_args();dsn=args.database_url or os.getenv('MEDIA_BATCH_DATABASE_URL') or os.getenv('KNOWLEDGE_DATABASE_URL')
    if not args.grade_saved and not args.source_records:p.error('--source-records required for model round')
    print(json.dumps(grade_saved(args.out) if args.grade_saved else run(args.out,dsn,args.source_records,args.reuse_generations),ensure_ascii=False,indent=2))
