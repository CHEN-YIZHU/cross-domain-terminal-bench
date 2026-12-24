python3 - <<'PY'
from pathlib import Path
import io,json,hashlib,gc,traceback
import numpy as np
from astropy.io import fits
from astropy.time import Time
from astropy import units as u
from astropy.coordinates import get_body_barycentric_posvel
from astropy.utils import iers
from scipy.interpolate import CubicSpline
from loguru import logger
logger.remove();iers.conf.auto_download=False
from pint.observatory.satellite_obs import get_satellite_observatory
from pint.toa import get_TOAs_array
from pint.models import get_model
root=Path('/tmp/takehome-v3-crab')
with fits.open(root/'crab.events.fits.gz',memmap=False) as h:
 ev=h['EVENTS'];g=h['GTI'];tz=float(ev.header.get('TIMEZERO',0));gtz=float(g.header.get('TIMEZERO',0))
 starts=np.asarray(g.data['START'],dtype=float)+gtz;stops=np.asarray(g.data['STOP'],dtype=float)+gtz
 assert np.all(np.diff(starts)>=0) and np.all(starts<stops)
 times=np.asarray(ev.data['TIME']);physical=times+tz
 idx=np.searchsorted(starts,physical,side='right')-1
 keep=(ev.data['DET_ID']==0)&(idx>=0)&(physical<stops[np.maximum(idx,0)])
 columns=[]
 for name in ['TIME','PI','DET_ID','DEADTIME','EVENT_FLAGS']:
  c=ev.columns[name];columns.append(fits.Column(name=name,format=c.format,unit=c.unit,array=ev.data[name][keep]))
 cropped=fits.BinTableHDU.from_columns(columns,name='EVENTS')
 for k in ['TELESCOP','INSTRUME','OBJECT','RA_OBJ','DEC_OBJ','MJDREFI','MJDREFF','TIMESYS','TIMEREF','TASSIGN','TIMEZERO','CLOCKAPP','LEAPINIT','TSTART','TSTOP']:
  if k in ev.header:cropped.header[k]=ev.header[k]
 cropped.header['EXPOSURE']=float(np.sum(stops-starts))
 path=root/'crab.detector00.fits.gz';gtih=g.copy()
 fits.HDUList([fits.PrimaryHDU(),cropped,gtih]).writeto(path,overwrite=True,checksum=True)
 summary={'selection':'One existing hardware detector (DET_ID=0), all native common GTIs; no photon synthesis, no thinning, no added gaps.',
 'source_event_sha256':'2394f6f09ca9d5e6f92426e52180bb61d7dee5542e7d9af9dd254324181decf5','source_rows':len(times),'selected_rows':int(keep.sum()),
 'native_gtis':len(starts),'exposure_seconds':float(np.sum(stops-starts)),'derived_bytes':path.stat().st_size,'derived_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
 print(json.dumps(summary),flush=True);(root/'detector-selection.json').write_text(json.dumps(summary,indent=2)+'\n')
 del ev,times,physical,idx,keep,h
 gc.collect()
hdr=cropped.header;sample=np.asarray(cropped.data['TIME'],dtype=float)[np.linspace(0,len(cropped.data)-1,24).round().astype(int)]+tz
tt=Time(hdr['MJDREFI'],hdr['MJDREFF']+sample/86400,format='mjd',scale='tt')
get_satellite_observatory('NICER-V3',str(root/'crab.orbit.fits.gz'),apply_gps2utc=False,overwrite=True)
par='PSR J0534+2200\nRAJ 05:34:31.9392\nDECJ +22:00:52.164\nF0 29.64\nPEPOCH 57970\nEPHEM DE421\nCLOCK TT(TAI)\nUNITS TDB\n'
model=get_model(io.StringIO(par))
try:
 toas=get_TOAs_array(tt,obs='NICER-V3',ephem=str(root/'de421.bsp'),include_bipm=False,planets=False,model=model)
 bary=model.get_barycentric_toas(toas)
 with fits.open(root/'crab.orbit.fits.gz') as h:
  orb=h[1];ot=np.asarray(orb.data['TIME'],dtype=float)+float(orb.header.get('TIMEZERO',0))
  xyz=np.column_stack([CubicSpline(ot,orb.data[a])(sample) for a in ['X','Y','Z']])
 ra=np.deg2rad(hdr['RA_OBJ']);dec=np.deg2rad(hdr['DEC_OBJ']);direction=np.array([np.cos(dec)*np.cos(ra),np.cos(dec)*np.sin(ra),np.sin(dec)])
 earth,velocity=get_body_barycentric_posvel('earth',tt.tdb,ephemeris=str(root/'de421.bsp'))
 romer=((earth.xyz.to_value(u.m).T+xyz)@direction)/299792458
 einstein=np.sum(xyz*velocity.xyz.to_value(u.m/u.s).T,axis=1)/(299792458**2)
 bmjd=bary.to_value(u.d) if hasattr(bary,'to_value') else np.asarray(bary)
 difference=(np.asarray(bmjd,dtype=np.longdouble)-np.asarray(tt.tdb.mjd,dtype=np.longdouble))*86400-romer-einstein
 result={'pint_samples':len(tt),'bary_minus_geocentric_tdb_seconds':((np.asarray(bmjd,dtype=np.longdouble)-np.asarray(tt.tdb.mjd,dtype=np.longdouble))*86400).astype(float).tolist(),
  'independent_astropy_cubic_max_abs_difference_seconds':float(np.max(np.abs(difference))),
  'difference_seconds':np.asarray(difference,dtype=float).tolist(),'note':'Independent approximation omits solar Shapiro delay; not a nanosecond timing claim.'}
 print(json.dumps(result),flush=True);(root/'barycentric-feasibility.json').write_text(json.dumps(result,indent=2)+'\n')
except Exception as e:
 print('PINT_PROTOTYPE_ERROR',type(e).__name__,str(e)[:1200],flush=True);traceback.print_exc(limit=5)
PY
