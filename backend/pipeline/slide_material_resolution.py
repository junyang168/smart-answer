"""Source-bound human adjudication; pending content never enters downstream packets."""
import hashlib
from backend.pipeline.slide_change_pilot import object_sha


def valid_resolution(asset):
    material=asset.get('source_material');resolution=asset.get('manual_resolution') or {}
    if not material or not resolution.get('actor') or resolution.get('decision') not in {'confirm_markdown','use_original_png'}:
        return False
    if (resolution.get('material_sha256')!=object_sha(material)
            or resolution.get('image_sha256')!=asset.get('image_sha256')):
        return False
    text=resolution.get('markdown')
    return isinstance(text,str) and hashlib.sha256(text.encode()).hexdigest()==resolution.get('markdown_sha256')


def consumer_markdown(asset):
    if valid_resolution(asset):
        r=asset['manual_resolution']
        return r['markdown'] if r['decision']=='confirm_markdown' else None
    return ((asset.get('source_material') or {}).get('markdown') or {}).get('verified')
