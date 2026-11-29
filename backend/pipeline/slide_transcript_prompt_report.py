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

if __name__=='__main__':
    import json
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',required=True,type=Path);a=p.parse_args()
    r=compare(a.out);print(json.dumps({'summaries':r['summaries'],'selected_version':r['selected_version']},ensure_ascii=False,indent=2))
