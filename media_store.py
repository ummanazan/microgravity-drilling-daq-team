"""Explicit local media attachments. Files are private to a known run and never executed."""
import hashlib
import math
import re
from uuid import uuid4


def attach_video(store, run_id, stream, size, mime, label):
    store.get(run_id)
    if mime not in {'video/webm','video/mp4'} or not 12 <= size <= 250_000_000:
        raise ValueError('Choose a WebM/MP4 clip between 12 bytes and 250 MB')
    media_id=uuid4().hex
    folder=store.root/run_id/'media'
    folder.mkdir(exist_ok=True)
    path=folder/(media_id+('.webm' if mime=='video/webm' else '.mp4'))
    remaining=size
    digest=hashlib.sha256()
    try:
        with path.open('xb') as out:
            first=True
            while remaining:
                chunk=stream.read(min(1024*1024,remaining))
                if not chunk:
                    raise ValueError('Incomplete video upload')
                if first:
                    if mime=='video/webm' and not chunk.startswith(b'\x1aE\xdf\xa3'):
                        raise ValueError('Invalid WebM container signature')
                    if mime=='video/mp4' and chunk[4:8]!=b'ftyp':
                        raise ValueError('Invalid MP4 container signature')
                    first=False
                out.write(chunk); digest.update(chunk); remaining-=len(chunk)
        media={'id':media_id,'filename':path.name,'name':str(label or 'Local video')[:128],
               'mime':mime,'bytes':size,'sha256':digest.hexdigest(),'offset_s':0,
               'synchronization':'MANUAL OFFSET; capture latency/clock drift not calibrated'}
        with store.lock:
            run=store.runs[run_id]
            run.setdefault('media',[]).append(media)
            store._save(run)
        return media
    except Exception:
        path.unlink(missing_ok=True)
        raise


def media_path(store,run_id,media_id):
    if not re.fullmatch(r'[a-f0-9]{32}',run_id) or not re.fullmatch(r'[a-f0-9]{32}',media_id):
        raise ValueError('Invalid media identity')
    run=store.get(run_id)
    media=next(m for m in run.get('media',[]) if m['id']==media_id)
    return store.root/run_id/'media'/media['filename']


def set_offset(store,run_id,media_id,offset):
    offset=float(offset)
    if not math.isfinite(offset) or not -3600 <= offset <= 3600:
        raise ValueError('Media offset must be finite and within one hour')
    with store.lock:
        run=store.runs[run_id]
        media=next(m for m in run.get('media',[]) if m['id']==media_id)
        media['offset_s']=offset
        store._save(run)
        return dict(media)
