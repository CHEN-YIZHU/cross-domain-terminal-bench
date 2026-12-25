"""Acquire one preregistered NASA validation observation with resumable transfer."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import time
import urllib.request

from astropy.io import fits

from authoring.nicer.prepare_dataset import subset

ROOT=Path(__file__).resolve().parents[2]


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def transfer(url,size,etag,source,connections):
    partial=source.with_suffix('.gz.part')
    prefix=partial.stat().st_size if partial.exists() else 0
    if prefix>size:
        raise ValueError('Unexpected oversized partial download')
    ranges=source.parent/'download-ranges';ranges.mkdir(exist_ok=True)
    chunks=[(a,min(a+64*1024**2,size)) for a in range(prefix,size,64*1024**2)]

    def fetch(bounds):
        lo,hi=bounds;target=ranges/f'{lo:012d}-{hi:012d}.part'
        for attempt in range(3):
            done=target.stat().st_size if target.exists() else 0
            if done==hi-lo:
                return target
            if done>hi-lo:
                raise ValueError('Oversized range file')
            start=lo+done
            try:
                request=urllib.request.Request(url,headers={'If-Match':etag,'Range':f'bytes={start}-{hi-1}'})
                with urllib.request.urlopen(request,timeout=60) as response:
                    if response.status!=206 or not response.headers.get('Content-Range','').startswith(f'bytes {start}-{hi-1}/'):
                        raise RuntimeError('Server did not honor the exact range')
                    with target.open('ab') as output:
                        while chunk:=response.read(1024**2):
                            output.write(chunk)
                if target.stat().st_size!=hi-lo:
                    raise RuntimeError('Range response was truncated')
                print('Verified range bytes',lo,hi,flush=True)
                return target
            except Exception as error:
                print('Range attempt failed',lo,attempt+1,type(error).__name__,flush=True)
                if attempt==2:
                    raise

    with ThreadPoolExecutor(max_workers=connections) as pool:
        parts=list(pool.map(fetch,chunks))
    assembled=source.with_suffix('.assembled.tmp')
    with assembled.open('wb') as output:
        for p in ([partial] if prefix else [])+parts:
            with p.open('rb') as incoming:
                shutil.copyfileobj(incoming,output,length=4*1024**2)
    if assembled.stat().st_size!=size:
        raise RuntimeError('Assembly length mismatch')
    assembled.replace(source)
    for p in ([partial] if prefix else [])+parts:
        p.unlink()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--orbit',required=True,type=Path)
    parser.add_argument('--connections',type=int,default=6,choices=range(1,9))
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    plan=ROOT/'research/nicer-joint/PROSPECTIVE-0106.json'
    record=json.loads(plan.read_text());url=record['archive_event_url']
    parameters=json.loads((ROOT/'research/nicer-joint/archive-science-calibration.json').read_text())
    frozen={'preregistration_sha256':sha(plan),'training_models':{k:v['parameters'] for k,v in parameters.items()},
            'epoch_tdb_mjd':57971.5,'created_before_reading_new_photons':True}
    frozen_file=args.out/'frozen-training-models.json'
    if not frozen_file.exists():
        frozen_file.write_text(json.dumps(frozen,indent=2)+'\n')
    elif json.loads(frozen_file.read_text())!=frozen:
        raise ValueError('Refusing to change frozen training models')
    with urllib.request.urlopen(urllib.request.Request(url,method='HEAD'),timeout=30) as reply:
        size=int(reply.headers['Content-Length']);etag=reply.headers['ETag']
    source=args.out/'1013010106.evt.gz'
    started=time.monotonic()
    if not source.exists():
        if shutil.disk_usage(args.out).free < size+8*1024**3:
            raise RuntimeError('Insufficient free space for full FITS validation')
        (args.out/'source-http.json').write_text(json.dumps({'url':url,'bytes':size,'etag':etag},indent=2)+'\n')
        transfer(url,size,etag,source,args.connections)
    if source.stat().st_size!=size:
        raise ValueError('Archived object size changed')
    inventory=json.loads((ROOT/'research/nicer-joint/product-inventory.json').read_text())
    expected=next(x['sha256'] for x in inventory['files'] if x['file']=='1013010106.orb.gz')
    if sha(args.orbit)!=expected:
        raise ValueError('Orbit hash mismatch')
    derived=args.out/'1013010106.events.fits.gz'
    if derived.exists():
        raise ValueError('Refusing to replace an existing derived event file')
    with fits.open(source,memmap=False,lazy_load_hdus=True) as h:
        header=h['EVENTS'].header
        if (not header.get('CLOCKAPP') or header['TIMESYS']!='TT'
                or str(header['OBS_ID']).strip()!='1013010106'):
            raise ValueError('Unexpected event identity or calibration')
    info=subset(source,derived,0)
    shutil.copyfile(args.orbit,args.out/'1013010106.orb.gz')
    info.update(event_url=url,event_bytes=size,event_etag=etag,event_sha256=sha(source),
                derived_sha256=sha(derived),orbit_sha256=expected,preregistration_sha256=sha(plan),
                frozen_training_models_sha256=sha(frozen_file),preparation_seconds=time.monotonic()-started)
    (args.out/'source-receipt.json').write_text(json.dumps(info,indent=2)+'\n')
    print('Preregistered observation prepared',info['rows'],'rows',flush=True)


if __name__=='__main__':
    main()
