import json
from PIL import Image
from backend.pipeline import media_operations as operations
from backend.pipeline.slide_change_pilot import save_json


def test_video_change_classification_uses_sol_image_subscription_contract(tmp_path,monkeypatch):
    folder=tmp_path/'slides';folder.mkdir()
    save_json(tmp_path/'master.json',{'source_sha256':'source'})
    save_json(folder/'manifest.json',{'identity':{'source_sha256':'source'}})
    save_json(folder/'candidates.json',{'candidates':[{'id':'c1'}]})
    image=folder/'pair.png';Image.new('RGB',(20,20),'blue').save(image)
    monkeypatch.setattr(operations.slides,'pair_image',lambda *args:image)
    monkeypatch.setattr(operations.slides,'selected_events',lambda *args:[])
    monkeypatch.setattr(operations.slides,'export_originals',lambda *args:[])
    monkeypatch.setattr(operations.slides,'visibility_timeline',lambda *args:[])
    seen=[]
    class Sol:
        model='gpt-6.1-sol'
        def __init__(self,provider,prompt,schema):
            assert provider=='openai';self.prompt=prompt;self.config={'text':{'format':{'schema':schema}}}
        def contents(self,ids,paths):
            assert ids==['c1'] and paths==[image]
            return [{'role':'user','content':[{'type':'input_image','image_url':'test-only'}]}]
        def generate(self,parts):
            schema=self.config['text']['format']['schema']['properties']['results']
            assert schema['minItems']==schema['maxItems']==1
            assert schema['items']['properties']['candidate_id']['enum']==['c1']
            seen.append(parts)
            return {'results':[{'candidate_id':'c1','kind':sorted(operations.slides.ALL_KINDS)[0],
                'confidence':1,'label':'test','reason':'test source'}]}
        def text(self,raw):return json.dumps(raw)
        def usage(self,raw):return {'estimated_usd_upper':0}
    monkeypatch.setattr(operations,'VisionReviewer',Sol)
    report=operations.classify_slides(tmp_path,provider='openai')
    assert report['events']==[] and len(seen)==1
