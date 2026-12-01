from datetime import date, datetime
import json
from zoneinfo import ZoneInfo

import pytest

from backend.config.reference_commentary_paths import reference_commentary_paths
from backend.reference_commentary import gmail_import as imp
from backend.reference_commentary.ocr import OcrPage
from backend.reference_commentary.store import VolumeStore, sha256_bytes


def test_nested_mime_and_actual_sender_date():
    payload = {'headers': [{'name': 'From', 'value': 'Jun <junyang168@gmail.com>'},
                            {'name': 'Subject', 'value': imp.SUBJECT}],
               'parts': [{'parts': [{'partId': '1.2', 'filename': '../../scan.jpeg',
                                    'body': {'data': 'eA', 'size': 1}},
                                   {'filename': 'other.txt', 'body': {}}]}]}
    assert imp.attachment_parts(payload)[0]['inline_data'] == 'eA'
    raw = {'payload': payload, 'internalDate': str(int(datetime(2026,12,1,23,30,tzinfo=ZoneInfo('America/Chicago')).timestamp()*1000))}
    assert imp.matching_message(raw, date(2026,12,1))
    assert not imp.matching_message(raw, date(2026,12,2))
    payload['headers'][0]['value'] = 'junyang168@gmail.com <other@example.com>'
    assert not imp.matching_message(raw, date(2026,12,1))


def test_resume_uses_cached_ocr_serial_store_and_chapter_assignments(tmp_path, monkeypatch):
    paths = reference_commentary_paths(tmp_path/'data', inbox=tmp_path/'Carson')
    batch = tmp_path/'batch'; batch.mkdir()
    items = []
    for i in (1,2):
        raw = f'image{i}'.encode(); (batch/f'{i}.jpeg').write_bytes(raw)
        items.append({'file':f'{i}.jpeg', 'sha256':sha256_bytes(raw), 'message_id':'msg',
                      'part_id':str(i), 'filename':'scan.jpeg'})
    manifest = {'chapter':1,'day':'2026-12-01','items':items,'mailbox':imp.SENDER}
    assignments = {items[0]['sha256']:1, items[1]['sha256']:2}
    monkeypatch.setattr(imp, 'prepared_image', lambda p,r:p.read_bytes())
    calls = []
    def ocr(jpeg):
        calls.append(jpeg)
        return OcrPage(str(60+int(jpeg[-1:])), 'text', 'test')
    # An interrupted store write must retain OCR and reuse it on resumption.
    real = imp.process_scan
    monkeypatch.setattr(imp,'process_scan',lambda *a,**kw:(_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        imp.apply_batch(paths,batch,manifest,180,assignments=assignments,ocr=ocr)
    assert len(calls)==2
    monkeypatch.setattr(imp,'process_scan',real)
    report=imp.apply_batch(paths,batch,manifest,180,assignments=assignments,ocr=ocr)
    assert len(calls)==2
    assert report['pages']==['61','62']
    store=VolumeStore(paths.volume('carson-ebc-matthew-1995-v1'),'carson-ebc-matthew-1995-v1')
    assert store.page(61)['chapters']==[1]
    assert store.page(62)['chapters']==[2]
    assert store.page(61)['image']['source']['gmail_message_id']=='msg'
    imp.apply_batch(paths,batch,manifest,180,assignments=assignments,ocr=ocr)
    assert len(calls)==2
    with pytest.raises(ValueError,match='settings changed'):
        imp.apply_batch(paths,batch,manifest,0,assignments=assignments,ocr=ocr)


def test_download_frozen_batch_detects_tampering_and_uses_safe_names(tmp_path):
    class Client:
        mailbox = imp.SENDER
        calls = 0
        def get(self, path, **params):
            self.calls += 1
            if path == 'messages':
                return {'messages': [{'id':'mail'}]}
            return {'id':'mail', 'internalDate':'1796140800000',
                    'payload':{'headers':[{'name':'From','value':imp.SENDER},
                                          {'name':'Subject','value':imp.SUBJECT}],
                               'parts':[{'partId':'1','filename':'../../scan.jpeg',
                                         'body':{'data':'eA','size':1}}]}}
        def attachment(self, message_id, part):
            return b'x'
    client = Client()
    day = datetime.fromtimestamp(1796140800, imp.ZONE).date()
    result = imp.download_batch(client,day,tmp_path/'batch',1,1,1)
    name = result['items'][0]['file']
    assert name.startswith('attachments/') and '..' not in name
    assert client.calls == 2
    imp.download_batch(client,day,tmp_path/'batch',1,1,1)
    assert client.calls == 2
    (tmp_path/'batch'/name).write_bytes(b'changed')
    with pytest.raises(ValueError, match='hash mismatch'):
        imp.download_batch(client,day,tmp_path/'batch',1,1,1)
