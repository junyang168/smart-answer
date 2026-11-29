"""Grade frozen prompt-calibration answers without opening holdouts before tuning."""
import argparse
from pathlib import Path
from backend.pipeline.slide_change_pilot import read_json, file_sha
from backend.pipeline.slide_transcript_prompt_calibration import grade, summary, immutable

BAD=('missing','extra','ambiguities_missing','ambiguity_edits','unnecessary_human','clean_corrupted')

def no_regression(before,after):
    return all(after[k]<=before[k] for k in BAD) and after['exact']>=before['exact']

def choose(results):
    old,new=results['v0'],results['v1']
    dev_old,dev_new=old['development'],new['development']
    improved=no_regression(dev_old,dev_new) and (
        any(dev_new[k]<dev_old[k] for k in BAD) or dev_new['exact']>dev_old['exact'])
    held=no_regression(old['holdout'],new['holdout'])
    return 'v1' if improved and held else 'v0'

def compare(out):
    out=Path(out)
    # All holdout scores remain unopened until the sole revision is frozen AND run.
    if not (out/'candidate-receipt.json').exists():raise ValueError('Candidate must be frozen and complete first')
    tune=read_json(out/'tuning-decision.json')
    if file_sha(out/'prompt-v1.txt')!=tune['prompt_sha256']:raise ValueError('Frozen revised prompt drift')
    data=read_json(out/'input.json');keys={k['case_id']:k for k in read_json(out/'key-draft.json')['cases']}
    results={};summaries={}
    for v in ('v0','v1'):
        results[v]=[{'id':c['id'],'split':c['split'],'grade':grade(read_json(out/'answers'/v/(c['id']+'.json'))['answer'],c,keys[c['id']])} for c in data['cases']]
        summaries[v]={split:summary([r for r in results[v] if r['split']==split]) for split in ('development','holdout')}
        summaries[v]['all']=summary(results[v])
    selected=choose(summaries)
    report={'schema_version':'slide-transcript-prompt-comparison.v1','summaries':summaries,'results':results,
        'selected_version':selected,'selection_rule':'Development Pareto improvement, no holdout regression; otherwise retain v0.',
        'input_sha256':file_sha(out/'input.json'),'key_approval_sha256':file_sha(out/'key-approved.json'),
        'tuning_decision_sha256':file_sha(out/'tuning-decision.json'),'production_writes':0}
    immutable(out/'comparison.json',report)
    immutable(out/'selection.json',{'selected_version':selected,'comparison_sha256':file_sha(out/'comparison.json')})
    return report

def regrade(out):
    """Append corrected effect-based grades; preserve old scores and model answers."""
    from backend.pipeline.slide_transcript_prompt_calibration import validate, reviewed_answer
    out=Path(out);prior=read_json(out/'comparison.json')
    data=read_json(out/'input.json');keys={k['case_id']:k for k in read_json(out/'key-draft.json')['cases']}
    results={};summaries={}
    for version in ('v0','v1'):
        results[version]=[{'id':c['id'],'split':c['split'],'grade':grade(read_json(out/'answers'/version/(c['id']+'.json'))['answer'],c,keys[c['id']])} for c in data['cases']]
        summaries[version]={split:summary([r for r in results[version] if r['split']==split]) for split in ('development','holdout')}
        summaries[version]['all']=summary(results[version])
    selected=choose(summaries)
    if selected!=prior['selected_version']:raise ValueError('Corrected selection changed: do not reuse a different version review')
    reviewed=[]
    for c in data['cases']:
        raw=read_json(out/'answers'/selected/(c['id']+'.json'))['answer']
        path=out/'reviews'/selected/(c['id']+'.json')
        if path.exists():raw=reviewed_answer(read_json(path)['answer'],validate(raw,c))
        reviewed.append({'id':c['id'],'split':c['split'],'grade':grade(raw,c,keys[c['id']])})
    report={'schema_version':'slide-transcript-prompt-comparison.v2','grading_version':'effect-equivalence-v2',
        'defect':'Initial grader required candidate spans to contain Key spans; narrower exact-equivalent replacements were falsely extra/missing.',
        'original_comparison_sha256':file_sha(out/'comparison.json'),'input_sha256':file_sha(out/'input.json'),
        'key_approval_sha256':file_sha(out/'key-approved.json'),'source_answers_unchanged':True,
        'new_model_calls':0,'production_writes':0,'selected_version':selected,'summaries':summaries,'results':results,
        'reviewed_summary':summary(reviewed),'reviewed_results':reviewed,
        'grader_sha256':file_sha(Path(__file__).with_name('slide_transcript_edit_grading.py')),
        'runner_sha256':file_sha(Path(__file__).with_name('slide_transcript_prompt_calibration.py')),
        'reporter_sha256':file_sha(Path(__file__))}
    immutable(out/'comparison-v2.json',report)
    return report

if __name__=='__main__':
    import json
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',required=True,type=Path);p.add_argument('--regrade',action='store_true');a=p.parse_args()
    r=regrade(a.out) if a.regrade else compare(a.out)
    print(json.dumps({k:r[k] for k in ('summaries','selected_version','reviewed_summary') if k in r},ensure_ascii=False,indent=2))
