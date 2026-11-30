from pathlib import Path
import pytest
from backend.pipeline.slide_change_pilot import file_sha, object_sha, save_json
from backend.pipeline.slide_master_calibration import check_inputs


@pytest.mark.parametrize('fault',['approval','case','png','duplicate'])
def test_frozen_eval_rejects_drift_before_any_model_dispatch(tmp_path,fault):
    png=tmp_path/'source.png';png.write_bytes(b'bound-original-png')
    cases=[{'id':f'p-{i}','target_paragraph':{'text':'原字'},'events':[{'local_png':str(png),'image_sha256':file_sha(png)}]} for i in range(24)]
    save_json(tmp_path/'input.json',{'audio_inputs':False,'production_writes':False,'cases':cases})
    keys={'input_sha256':file_sha(tmp_path/'input.json'),'cases':[{'case_id':c['id'],'source_case_sha256':object_sha(c)} for c in cases]}
    save_json(tmp_path/'key-draft.json',keys)
    save_json(tmp_path/'key-approved.json',{'status':'owner_confirmed','source_input_sha256':file_sha(tmp_path/'input.json'),'approved_draft_sha256':file_sha(tmp_path/'key-draft.json')})
    assert len(check_inputs(tmp_path)[0]['cases'])==24
    if fault=='png':png.write_bytes(b'changed')
    elif fault=='approval':save_json(tmp_path/'key-approved.json',{'status':'draft'})
    else:
        if fault=='case':cases[0]['target_paragraph']['text']='改過'
        else:cases[1]['id']=cases[0]['id']
        save_json(tmp_path/'input.json',{'audio_inputs':False,'production_writes':False,'cases':cases})
    with pytest.raises(ValueError):check_inputs(tmp_path)


@pytest.mark.parametrize('fault',['parent_unknown','changed_parent_receipt','changed_key'])
def test_followup_cannot_change_the_signed_key_or_bypass_unknown_calls(tmp_path,fault):
    parent=tmp_path/'campaign';parent.mkdir();png=parent/'original.png';png.write_bytes(b'original')
    cases=[{'id':str(i),'events':[{'local_png':str(png),'image_sha256':file_sha(png)}]} for i in range(24)]
    save_json(parent/'input.json',{'audio_inputs':False,'production_writes':False,'cases':cases})
    save_json(parent/'key-draft.json',{'input_sha256':file_sha(parent/'input.json'),'cases':[{'case_id':c['id'],'source_case_sha256':object_sha(c)} for c in cases]})
    save_json(parent/'key-approved.json',{'status':'owner_confirmed'})
    save_json(parent/'receipt.json',{'complete':True})
    state=parent/'model/calls/call/state.json';save_json(state,{'status':'complete'})
    out=parent/'rounds/v3';out.mkdir(parents=True)
    for name in ['input.json','key-draft.json']:(out/name).write_bytes((parent/name).read_bytes())
    save_json(out/'key-approved.json',{'status':'owner_confirmed','source_input_sha256':file_sha(out/'input.json'),'approved_draft_sha256':file_sha(out/'key-draft.json')})
    authority={'scope':'one_round','owner_instruction':'再测一轮','parent_root':str(parent),'parent_receipt_sha256':file_sha(parent/'receipt.json'),'parent_key_approval_sha256':file_sha(parent/'key-approved.json')}
    save_json(out/'round-authority.json',authority)
    assert len(check_inputs(out)[0]['cases'])==24
    if fault=='parent_unknown':save_json(state,{'status':'sent_outcome_unknown'})
    elif fault=='changed_parent_receipt':save_json(parent/'receipt.json',{'changed':True})
    else:
        save_json(parent/'key-draft.json',{'changed':True})
    with pytest.raises(ValueError):check_inputs(out)
