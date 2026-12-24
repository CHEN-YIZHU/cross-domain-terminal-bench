python3 -m pip install -q numpy==2.2.6 scipy==1.15.3 astropy==7.0.2 pint-pulsar==1.1.1 pytest==8.3.5 pytest-asyncio==0.26.0 requests==2.32.3 pytest-mock==3.14.0 cloudpickle==3.1.1 aiohttp==3.11.18 >/tmp/takehome-v3-pip.log 2>&1
printf 'dependency_install_exit=%s\n' "$?"
python3 - <<'PY'
from pathlib import Path
import urllib.request,json,hashlib,time,concurrent.futures
from astropy.io import fits
root=Path('/tmp/takehome-v3-crab');root.mkdir(exist_ok=True)
urls={
 'crab.events.fits.gz':'https://nasa-heasarc.s3.amazonaws.com/nicer/data/obs/2017_08/1013010101/xti/event_cl/ni1013010101_0mpu7_cl.evt.gz',
 'crab.orbit.fits.gz':'https://nasa-heasarc.s3.amazonaws.com/nicer/data/obs/2017_08/1013010101/auxil/ni1013010101.orb.gz',
 'crab.filter.fits.gz':'https://nasa-heasarc.s3.amazonaws.com/nicer/data/obs/2017_08/1013010101/auxil/ni1013010101.mkf.gz',
 'de421.bsp':'https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de421.bsp',
}
def one(item):
 name,url=item;start=time.monotonic();p=root/name;h=hashlib.sha256()
 try:
  with urllib.request.urlopen(url,timeout=40) as r,p.open('wb') as out:
   while True:
    b=r.read(1024*1024)
    if not b:break
    h.update(b);out.write(b)
  info={'file':name,'url':url,'bytes':p.stat().st_size,'sha256':h.hexdigest(),'seconds':round(time.monotonic()-start,3)}
  if name.endswith('.fits.gz'):
   with fits.open(p,memmap=False) as hdus:
    hdr=hdus[1].header;keys=['OBJECT','RA_OBJ','DEC_OBJ','MJDREFI','MJDREFF','TIMEZERO','TIMESYS','CLOCKAPP','TSTART','TSTOP','EXPOSURE','TIMEREF']
    info['headers']={k:hdr[k] for k in keys if k in hdr};info['hdus']=[{'name':a.name,'rows':a.header.get('NAXIS2',0)} for a in hdus]
  (root/(name+'.metadata.json')).write_text(json.dumps(info,indent=2)+'\n')
  print(json.dumps(info),flush=True)
 except Exception as e:print(json.dumps({'file':name,'error_type':type(e).__name__,'status':getattr(e,'code',None),'partial_bytes':p.stat().st_size if p.exists() else 0}),flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(one,urls.items()))
PY
