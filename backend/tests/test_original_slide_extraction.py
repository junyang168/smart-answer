import copy
import json
from pathlib import Path
from PIL import Image
import pytest
from backend.pipeline import original_slide_extraction as extraction
from backend.pipeline.slide_change_pilot import file_sha, read_json


class FakeVision:
    calls=[]
    def __init__(self,provider,prompt,schema):
        self.provider=provider;self.prompt=prompt;self.schema=schema
        self.model='gpt-6.1-sol' if provider=='openai' else 'gemini-3.8-flash';self.config={}
    def contents(self,ids,paths):
        self.ids=ids
        return [{'content':[]}] if self.provider=='openai' else []
    def generate(self,contents):
        self.calls.append((self.provider,self.prompt,list(self.ids)))
        if self.schema is extraction.CLASSIFICATION:
            rows=[{'asset_id':i,'kind':'text' if n==0 else 'diagram','reason':'visible form','uncertainties':[]} for n,i in enumerate(self.ids)]
        else:
            rows=[{'asset_id':i,'markdown':'【黃】可見文字【/黃】 καὶ','uncertainties':[]} for i in self.ids]
            if self.schema is extraction.REVIEW:
                for r in rows:r['changes']=[]
        return {'status':'completed','transport':'agy_subscription' if self.provider=='gemini' else 'codex_subscription','answer':{'results':rows}}
    def text(self,raw):return json.dumps(raw['answer'])
    def usage(self,raw):return {'basis':'test subscription'}


def events(tmp_path):
    rows=[]
    for n,color in enumerate(['red','green']):
        p=tmp_path/f'{n}.png';Image.new('RGB',(40,30),color).save(p)
        rows.append({'event_id':f'c-{n:04}','path':str(p),'image_sha256':file_sha(p),
                     'time_ms':n*10000,'capture_ms':n*10000+100,'kind':'new_page'})
    return rows


def test_original_png_routes_review_once_and_replay_has_zero_calls(tmp_path,monkeypatch):
    monkeypatch.setattr(extraction,'VisionReviewer',FakeVision);FakeVision.calls=[]
    rows=events(tmp_path);out=tmp_path/'out'
    result=extraction.extract_originals(rows,out,source_video_sha256='1'*64)
    assert len(FakeVision.calls)==3
    assert [call[0] for call in FakeVision.calls]==['openai','openai','openai']
    assert all(proof['transport']=='codex_subscription' and proof['model']=='gpt-6.1-sol'
               for a in result['assets'] for proof in a['source_material']['provenance'].values())
    assert [a['source_material']['input_form'] for a in result['assets']]==['reviewed_markdown','original_png']
    assert all(a['svg'] is None and (out/a['original_image']).read_bytes()==Path(r['path']).read_bytes() for a,r in zip(result['assets'],rows))
    assert result['assets'][0]['source_material']['markdown']['reviewed']['markdown'].endswith('καὶ')
    assert all(a['source_material']['human_review'] is None for a in result['assets'])
    assert extraction.extract_originals(rows,out,source_video_sha256='1'*64)==result
    assert len(FakeVision.calls)==3
    # Same PNG can recur in a new event without duplicating its material within the frozen input.
    repeated=extraction.extract_originals([*rows,{**rows[0],'event_id':'repeated','time_ms':50000}],tmp_path/'repeat',source_video_sha256='1'*64)
    assert len(repeated['assets'])==2 and len(repeated['occurrences'])==3
    changed=copy.deepcopy(rows);changed[0]['capture_ms']+=1
    with pytest.raises(ValueError,match='another input'):
        extraction.extract_originals(changed,out,source_video_sha256='1'*64)
    Path(rows[0]['path']).write_bytes(b'changed')
    with pytest.raises(ValueError,match='PNG changed'):
        extraction.extract_originals(rows,tmp_path/'bad',source_video_sha256='1'*64)


def test_unknown_call_never_reissued(tmp_path,monkeypatch):
    class Unknown(FakeVision):
        def generate(self,contents):raise TimeoutError('no confirmed outcome')
    monkeypatch.setattr(extraction,'VisionReviewer',Unknown)
    rows=events(tmp_path);out=tmp_path/'out'
    with pytest.raises(TimeoutError):extraction.extract_originals(rows,out,source_video_sha256='1'*64)
    monkeypatch.setattr(extraction,'VisionReviewer',FakeVision);FakeVision.calls=[]
    with pytest.raises(ValueError,match='never resend'):
        extraction.extract_originals(rows,out,source_video_sha256='1'*64)
    assert not FakeVision.calls


def test_color_boundaries_cannot_silently_cross_or_remain_unclosed():
    extraction.validate_markdown('【黃】文字【/黃】 【綠色】文字【/綠色】')
    with pytest.raises(ValueError):extraction.validate_markdown('【黃】字【/綠】')
    with pytest.raises(ValueError):extraction.validate_markdown('【黃】字')


def test_original_slide_steps_reject_flash_before_dispatch(tmp_path):
    with pytest.raises(ValueError,match='require Sol subscription'):
        extraction._step(tmp_path,'classify',[],extraction.ROUTE_PROMPT,extraction.CLASSIFICATION,
                         'gemini',max_calls=1,budget_usd=1)



def test_explicit_ids_resolve_reordered_answers_without_heuristic_matching(tmp_path,monkeypatch):
    class Reverse(FakeVision):
        def generate(self,contents):
            raw=super().generate(contents)
            raw['answer']['results'].reverse()
            return raw
    monkeypatch.setattr(extraction,'VisionReviewer',Reverse)
    result=extraction.extract_originals(events(tmp_path),tmp_path/'reverse',source_video_sha256='1'*64)
    assert result['assets'][0]['source_material']['kind']=='text'
    assert result['assets'][1]['source_material']['kind']=='diagram'
    assert result['assets'][0]['source_material']['provenance']['classify']['normalized_response_order']


def test_accent_and_punctuation_notes_do_not_require_human_but_content_does(tmp_path,monkeypatch):
    class Notes(FakeVision):
        def generate(self,contents):
            raw=super().generate(contents)
            if self.schema is extraction.REVIEW:
                raw['answer']['results'][0]['uncertainties']=[{'bbox':[0,0,10,10],'quote':'καὶ',
                    'reason':'重音與標點差異','impact':'transcription'}]
            return raw
    monkeypatch.setattr(extraction,'VisionReviewer',Notes)
    result=extraction.extract_originals(events(tmp_path),tmp_path/'notes',source_video_sha256='1'*64)
    material=result['assets'][0]['source_material']
    assert material['human_review'] is None and material['review_status']=='automatic'
    assert material['markdown']['verified'].endswith('καὶ')
