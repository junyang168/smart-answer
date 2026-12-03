"""Explicitly seed independent legacy draft copies into an isolated preview."""
import hashlib,json,os,tempfile
from pathlib import Path
from .runtime import atomic

FOLDERS=('script','script_patched','script_review','script_published')


def copy_legacy_snapshot(catalog,review,receipt):
    catalog=Path(catalog).resolve(strict=True);review=Path(review).resolve(strict=True)
    cfg=json.loads((review/'config/media_pipeline.json').read_text())
    if (catalog==review or review.is_relative_to(catalog) or catalog.is_relative_to(review) or Path(cfg['catalog_root']).resolve()!=catalog
            or Path(cfg['review_root']).resolve()!=review):
        raise ValueError('An explicit isolated catalog/review configuration is required')
    saved=[]
    for name in FOLDERS:
        for source in sorted((catalog/name).glob('*.json')):
            data=source.read_bytes();json.loads(data)
            saved.append((source,Path(name)/source.name,data,hashlib.sha256(data).hexdigest()))
    result=[]
    for source,relative,data,sha in saved:
        target=review/relative
        target.parent.mkdir(exist_ok=True)
        if not target.parent.resolve().is_relative_to(review) or target.is_symlink():
            raise ValueError('Preview must not write through catalog symlinks')
        status='protected_existing'
        if target.exists():
            if target.read_bytes()==data:status='already_present'
        else:
            fd,temp=tempfile.mkstemp(prefix='.catalog-copy-',dir=target.parent)
            try:
                with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
                try:os.link(temp,target);status='copied'
                except FileExistsError:pass  # A concurrent draft wins; never replace it.
            finally:Path(temp).unlink(missing_ok=True)
        result.append({'path':str(relative),'source_sha256':sha,'disposition':status})
    if any(hashlib.sha256(source.read_bytes()).hexdigest()!=sha for source,_,_,sha in saved):
        raise ValueError('Catalog changed during preview snapshot; no source files were written')
    value={'schema_version':'media-preview-catalog.v1','catalog_root':str(catalog),'review_root':str(review),
           'model_calls':0,'files':result,'copied':sum(r['disposition']=='copied' for r in result),
           'protected_existing':sum(r['disposition']=='protected_existing' for r in result)}
    atomic(Path(receipt),value)
    return value


def copy_review_snapshot(catalog,review,receipt):
    """Copy complete committed Editor bundles, activating each context last."""
    import fcntl,shutil
    from .runtime import file_sha
    catalog=Path(catalog).resolve(strict=True);review=Path(review).resolve(strict=True)
    cfg=json.loads((review/'config/media_pipeline.json').read_text())
    if (catalog==review or review.is_relative_to(catalog) or catalog.is_relative_to(review)
            or Path(cfg['catalog_root']).resolve()!=catalog or Path(cfg['review_root']).resolve()!=review):
        raise ValueError('An explicit isolated catalog/review configuration is required')
    parent=review/'transcript_review';parent.mkdir(exist_ok=True);results=[]
    if not parent.resolve().is_relative_to(review):raise ValueError('Preview Editor must remain inside isolated root')
    for context in sorted((catalog/'transcript_review').glob('*/context.json')):
        folder=context.parent;target=parent/folder.name
        if target.exists():
            results.append({'item':folder.name,'disposition':'protected_existing'});continue
        lock=folder/'workflow.lock'
        if not lock.is_file():
            results.append({'item':folder.name,'disposition':'missing_source_lock'});continue
        with lock.open('rb') as held:
            try:fcntl.flock(held,fcntl.LOCK_SH|fcntl.LOCK_NB)
            except BlockingIOError:
                results.append({'item':folder.name,'disposition':'source_busy'});continue
            if list((folder/'operations').glob('*.prepared.json')) or (folder/'production-link.json').exists():
                results.append({'item':folder.name,'disposition':'source_handoff_pending'});continue
            value=json.loads(context.read_text());script=review/'script_review'/f'{folder.name}.json'
            if not script.exists() or file_sha(script)!=value['script_sha256']:
                results.append({'item':folder.name,'disposition':'protected_script_version'});continue
            files=[p for p in folder.rglob('*') if p.is_file() and p.suffix!='.lock']
            hashes={str(p.relative_to(folder)):file_sha(p) for p in files}
            with tempfile.TemporaryDirectory(prefix='.catalog-review-',dir=parent) as temporary:
                staged=Path(temporary)/folder.name;staged.mkdir()
                for source in files:
                    dest=staged/source.relative_to(folder);dest.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(source,dest)
                if any(file_sha(folder/name)!=sha or file_sha(staged/name)!=sha for name,sha in hashes.items()):
                    raise ValueError('Editor source changed during preview snapshot')
                if file_sha(script)!=value['script_sha256']:
                    raise ValueError('Preview manuscript changed during Editor snapshot')
                if target.exists():raise ValueError('Preview Editor appeared during snapshot; preserved')
                staged.rename(target)
            results.append({'item':folder.name,'disposition':'copied','files':hashes})
    result={'schema_version':'media-preview-editor-snapshot.v1','model_calls':0,'items':results,
            'copied':sum(r['disposition']=='copied' for r in results)}
    atomic(Path(receipt),result);return result
