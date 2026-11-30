"""Complete optional scripture-page text with the existing original-PNG/Sol workflow."""
import copy
from pathlib import Path
from backend.api.sc_api.transcript_review import ReviewStore, ReviewError, read, digest, file_hash
from backend.pipeline.scripture_slide_references import catalog
from backend.pipeline.slide_change_pilot import save_json, object_sha
from backend.pipeline.slide_refresh import authorize, verify_materials
from backend.pipeline.original_slide_extraction import extract_originals

POLICY = 'scripture-reference-materials.v1'


def prepare(root, item, out, actor):
    store=ReviewStore(Path(root));out=Path(out);out.mkdir(parents=True,exist_ok=True)
    path=out/'plan.json'
    if path.exists():
        plan=read(path)
        if (plan['root'],plan['item'],plan['actor'])!=(str(store.root.resolve()),item,actor):
            raise ValueError('Scripture material job belongs to another source')
        return plan
    with store.lock(item):
        metadata=authorize(store,item,actor);_,context=store.load(item)
        source=catalog(store,item,context);events=[]
        for r in source['references']:
            png=store.folder(item)/'scripture-reference-assets'/(r['image_sha256']+'.png')
            if file_hash(png)!=r['image_sha256']:raise ValueError('Scripture PNG source drift')
            target=out/'inputs'/(r['image_sha256']+'.png');target.parent.mkdir(exist_ok=True)
            if target.exists() and file_hash(target)!=r['image_sha256']:raise ValueError('Frozen scripture PNG drift')
            if not target.exists():target.write_bytes(png.read_bytes())
            events.append({'event_id':r['event_id'],'image_sha256':r['image_sha256'],'path':str(target.resolve()),
                'time_ms':r['time_ms'],'capture_ms':r['capture_ms'],'kind':'scripture_reference_only'})
        if not events:raise ValueError('No scripture reference pages')
        plan={'policy':POLICY,'root':str(store.root.resolve()),'item':item,'actor':actor,
            'metadata_sha256':metadata,'catalog_sha256':digest(source),
            'source_video_sha256':context['source_video_sha256'],'events':events}
        save_json(path,plan)
        return plan


def verify_source(store,plan):
    if authorize(store,plan['item'],plan['actor'])!=plan['metadata_sha256']:
        raise ValueError('Scripture material ownership changed')
    _,context=store.load(plan['item'])
    if digest(catalog(store,plan['item'],context))!=plan['catalog_sha256']:
        raise ValueError('Scripture reference catalog changed')
    for e in plan['events']:
        live=store.folder(plan['item'])/'scripture-reference-assets'/(e['image_sha256']+'.png')
        if file_hash(live)!=e['image_sha256'] or file_hash(Path(e['path']))!=e['image_sha256']:
            raise ValueError('Scripture PNG source drift')


def execute(plan,out,*,max_calls=9,budget_usd=1.5):
    out=Path(out);store=ReviewStore(Path(plan['root']));item=plan['item'];actor=plan['actor']
    with store.lock(item):verify_source(store,plan)
    evidence=extract_originals(plan['events'],out/'extraction',source_video_sha256=plan['source_video_sha256'],
        batch_size=3,max_calls=max_calls,budget_usd=budget_usd)
    verify_materials(evidence,out/'extraction')
    by_id={a['asset_id']:a for a in evidence['assets']}
    materials={o['event_id']:copy.deepcopy(by_id[o['asset_id']]['source_material']) for o in evidence['occurrences']}
    if set(materials)!={e['event_id'] for e in plan['events']}:
        raise ValueError('Scripture material event scope changed')
    if any(materials[e['event_id']]['image_sha256']!=e['image_sha256'] for e in plan['events']):
        raise ValueError('Scripture material image differs from catalog')
    value={'policy':POLICY,'item':item,'catalog_sha256':plan['catalog_sha256'],
        'evidence_sha256':file_hash(out/'extraction/slide_evidence.json'),'materials':materials}
    operation='scripture-materials-'+digest(value)[:24];value['operation_id']=operation
    request={'materials_sha256':digest(value)}
    with store.lock(item):
        verify_source(store,plan)
        prior=store.receipt(item,operation,actor,request)
        target=store.folder(item)/'scripture-reference-materials.json'
        if prior:
            if file_hash(target)!=prior['materials_sha256']:raise ValueError('Scripture material postimage changed')
            return prior
        if target.exists():raise ReviewError(409,'已有經文參考文字，不覆寫既有材料')
        result={'references':len(materials),'markdowns':sum(bool(m.get('markdown')) and not m.get('human_review') for m in materials.values()),
            'pending':sum(bool(m.get('human_review')) for m in materials.values()),'operation_id':operation,'materials_sha256':digest(value)}
        return store.execute(item,operation,{'state':'prepared','actor':actor,'request_sha256':digest(request),
            'result':result,'files':[store.journal_entry(target,value,item)]})


def load_materials(store,item,source):
    value=read(store.folder(item)/'scripture-reference-materials.json')
    if value is None:return {}
    import re
    operation=value.get('operation_id','')
    if not re.fullmatch(r'scripture-materials-[a-f0-9]{24}',operation):raise ReviewError(409,'經文文字缺少提交證明')
    receipt=read(store.folder(item)/'operations'/(operation+'.json'),{})
    if (value.get('policy')!=POLICY or value.get('item')!=item or value.get('catalog_sha256')!=digest(source)
            or receipt.get('state')!='committed' or receipt.get('result',{}).get('materials_sha256')!=digest(value)):
        raise ReviewError(409,'經文參考文字來源版本不一致')
    expected={r['event_id']:r for r in source['references']}
    if set(value['materials'])!=set(expected):raise ReviewError(409,'經文文字範圍不一致')
    for sid,m in value['materials'].items():
        image=store.folder(item)/'scripture-reference-assets'/(expected[sid]['image_sha256']+'.png')
        if file_hash(image)!=expected[sid]['image_sha256']:raise ReviewError(409,'經文原圖版本不一致')
        md=m.get('markdown')
        if m['image_sha256']!=expected[sid]['image_sha256'] or (md and any(object_sha(md[k])!=md[k+'_sha256'] for k in ('draft','reviewed','verified'))):
            raise ReviewError(409,'經文文字或圖片版本不一致')
    return value['materials']


def main():
    import argparse,json
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',required=True,type=Path);p.add_argument('--item',required=True)
    p.add_argument('--out',required=True,type=Path);p.add_argument('--actor',required=True)
    p.add_argument('--max-calls',type=int,default=9);p.add_argument('--budget-usd',type=float,default=1.5)
    a=p.parse_args();plan=prepare(a.root,a.item,a.out,a.actor)
    print(json.dumps(execute(plan,a.out,max_calls=a.max_calls,budget_usd=a.budget_usd),ensure_ascii=False))


if __name__=='__main__':main()
