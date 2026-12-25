"""Independently audit products, recompute PINT clocks and verify coherent timing."""

from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from astropy.io import fits
import numpy as np

from clock import reference_clock
from common import child, result, submission

DATA = Path('/app/data')
PRIVATE = Path('/tests/holdout')


def number(value):
    try:
        return type(value) in (int,float) and math.isfinite(value)
    except OverflowError:
        return False


def vector(value, n):
    return type(value) is list and len(value)==n and all(number(x) for x in value)


def unique(pairs):
    answer = dict(pairs)
    if len(answer)!=len(pairs):
        raise ValueError('duplicate JSON key')
    return answer


def parse(raw, cfg):
    if raw is None:
        raise ValueError('missing output')
    d = json.loads(raw,object_pairs_hook=unique)
    if type(d) is not dict or set(d)!={'audit','frequency_hz','derivative_hz_per_s','coherent_power','visits'}:
        raise ValueError('unexpected result fields')
    if not all(number(d[k]) for k in ('frequency_hz','derivative_hz_per_s','coherent_power')):
        raise ValueError('invalid model quantities')
    if type(d['audit']) is not list or len(d['audit'])>100:
        raise ValueError('invalid audit list')
    for x in d['audit']:
        if type(x) is not dict or set(x)!={'file','sha256','kind','obsid','status'} or not all(type(v) is str for v in x.values()):
            raise ValueError('invalid audit entry')
    if type(d['visits']) is not dict or set(d['visits'])!=set(cfg['visits']):
        raise ValueError('wrong visit list')
    keys={'rows_before','rows_in_gti','events','tt_exposure_s','tdb_probes_s','mean_h1','mean_h2','phase_counts','phase_exposure_tdb_s'}
    for v in d['visits'].values():
        if type(v) is not dict or set(v)!=keys:
            raise ValueError('unexpected visit fields')
        if not all(type(v[k]) is int and v[k]>=0 for k in ('rows_before','rows_in_gti','events')):
            raise ValueError('invalid row counts')
        if not number(v['tt_exposure_s']) or not vector(v['tdb_probes_s'],3) or not all(vector(v[k],2) for k in ('mean_h1','mean_h2')):
            raise ValueError('invalid visit measurements')
        if not all(vector(v[k],cfg['phase_bins']) for k in ('phase_counts','phase_exposure_tdb_s')):
            raise ValueError('invalid phase arrays')
        if not all(type(x) is int and x>=0 for x in v['phase_counts']) or any(x<0 for x in v['phase_exposure_tdb_s']):
            raise ValueError('invalid histogram values')
    return d


def catalog(directory):
    rows={}
    for p in (directory/'products').rglob('*'):
        if not p.is_file():
            continue
        with fits.open(p,memmap=False) as h:
            kind='EVENTS' if 'EVENTS' in h else 'ORBIT'
            ids={str(x.header['OBS_ID']).strip() for x in h if 'OBS_ID' in x.header}
            if len(ids)!=1:
                raise RuntimeError('author input has ambiguous identity')
            obs=next(iter(ids))
        rows[str(p.relative_to(directory/'products'))]={'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'kind':kind,'obsid':obs,'path':p}
    return rows


def verify_audit(given, expected, visits):
    byname={x['file']:x for x in given}
    if len(byname)!=len(given) or set(byname)!=set(expected):
        return False
    grouped=defaultdict(list)
    for name,meta in expected.items():
        row=byname[name]
        if any(row[k]!=meta[k] for k in ('sha256','kind','obsid')):
            return False
        grouped[meta['sha256']].append(row)
    for group in grouped.values():
        if group[0]['obsid'] in visits:
            if sum(x['status']=='used' for x in group)!=1 or any(x['status'] not in ('used','duplicate') for x in group):
                return False
        else:
            if not any(x['status']=='unrequested' for x in group) or any(x['status'] not in ('unrequested','duplicate') for x in group):
                return False
    return True


def effective_intervals(starts,stops,windows):
    # Independent endpoint sweep builds the intersection of two interval unions.
    changes=[]
    for a,b in zip(starts,stops):
        changes.extend(((float(a),1,0),(float(b),-1,0)))
    if windows is None:
        windows=[(float(np.min(starts)),float(np.max(stops)))]
    for a,b in windows:
        changes.extend(((float(a),0,1),(float(b),0,-1)))
    changes.sort()
    a=b=0
    active=None
    intervals=[]
    for t, da, db in changes:
        before=a>0 and b>0
        a+=da;b+=db
        after=a>0 and b>0
        if not before and after:
            active=t
        if before and not after and t>active:
            intervals.append((active,t))
    return np.asarray(intervals,dtype=float).reshape(-1,2)


def load_visit(events_path,orbit_path,name,epoch):
    with fits.open(events_path,memmap=False) as h:
        e,g=h['EVENTS'],h['GTI']
        t=np.asarray(e.data['TIME'],dtype=float)+e.header['TIMEZERO']
        starts=np.asarray(g.data['START'],dtype=float)+g.header['TIMEZERO']
        stops=np.asarray(g.data['STOP'],dtype=float)+g.header['TIMEZERO']
        clock=reference_clock(e.header,starts,stops,orbit_path,DATA/'de421.bsp','nicer-archive-'+name)
        native=np.zeros(len(t),dtype=bool)
        for a,b in zip(starts,stops):
            native|=(t>=a)&(t<b)
        bary=np.full(len(t),np.nan)
        bary[native]=clock(t[native],epoch)
        return {'met':t,'pi':e.data['PI'].copy(),'det':e.data['DET_ID'].copy(),
                'starts':starts,'stops':stops,'clock':clock,'bary':bary,'native':native}


def select(v,cfg,obs):
    intervals=effective_intervals(v['starts'],v['stops'],cfg['tt_windows'][obs])
    mask=np.zeros(len(v['met']),dtype=bool)
    for a,b in intervals:
        mask|=(v['met']>=a)&(v['met']<b)
    inside=int(mask.sum())
    low,high=cfg['pi_range']
    mask&=(v['pi']>=low)&(v['pi']<high)
    if cfg['detector_ids'] is not None:
        mask&=np.isin(v['det'],cfg['detector_ids'])
    return v['bary'][mask],intervals,inside


def exact_exposure(intervals,f,d,bins):
    # Invert the quadratic at every phase-bin boundary, with stable local roots.
    output=np.zeros(bins)
    for start,stop in intervals:
        points=np.linspace(start,stop,int(np.ceil((stop-start)/10))+1)
        for a,b in zip(points[:-1],points[1:]):
            p=f*a+.5*d*a*a
            q=f*b+.5*d*b*b
            middle=np.arange(np.floor(p*bins)+1,np.ceil(q*bins))/bins
            delta=middle-p
            initial=f+d*a
            roots=2*delta/(initial+np.sqrt(initial*initial+2*d*delta))
            ticks=np.concatenate(([0.],roots,[b-a]))
            offsets=(ticks[:-1]+ticks[1:])/2
            phase=p+initial*offsets+.5*d*offsets*offsets
            cells=np.floor(np.remainder(phase,1)*bins).astype(int)
            output+=np.bincount(cells,weights=np.diff(ticks),minlength=bins)
    return output


def waves(t,f,d):
    angle=2*np.pi*np.remainder((f+.5*d*t)*t,1.)
    return np.array([np.cos(k*angle).sum()+1j*np.sin(k*angle).sum() for k in (1,2)])


def validate(out,visits,held,cfg,case,expected,check):
    check('product_audit',verify_audit(out['audit'],expected,cfg['visits']))
    f,d=out['frequency_hz'],out['derivative_hz_per_s']
    allowed=cfg['frequency_range_hz'][0]<=f<=cfg['frequency_range_hz'][1] and cfg['derivative_range_hz_per_s'][0]<=d<=cfg['derivative_range_hz_per_s'][1]
    check('parameters',allowed)
    if not allowed:
        return
    total=np.zeros(2,dtype=complex);count=0
    for obs in cfg['visits']:
        v=visits[obs];given=out['visits'][obs]
        t,intervals,in_gti=select(v,cfg,obs)
        exposure=float(np.diff(intervals).sum())
        check('selection',given['rows_before']==len(v['met']) and given['rows_in_gti']==in_gti and given['events']==len(t) and abs(given['tt_exposure_s']-exposure)<=5e-6,obsid=obs,events=len(t),native_exposure_s=exposure)
        error=float(np.max(np.abs(t[[0,len(t)//2,-1]]-given['tdb_probes_s'])))
        check('clock',error<=5e-6,obsid=obs,max_error_s=error)
        z=waves(t,f,d);total+=z;count+=len(t)
        supplied=np.array([complex(*given['mean_h1']),complex(*given['mean_h2'])])
        check('phasors',bool(np.all(abs(z/len(t)-supplied)<=.00012)),obsid=obs)
        # Propagate the declared 5-microsecond clock tolerance to edge assignments.
        phase=np.remainder((f+.5*d*t)*t,1)*cfg['phase_bins']
        bins=cfg['phase_bins'];tol=5e-6*np.max(abs(f+d*t))*bins
        center=np.floor(phase).astype(int)%bins
        boundary=np.minimum(phase-np.floor(phase),np.ceil(phase)-phase)<=tol
        lower=np.bincount(center[~boundary],minlength=bins)
        upper=lower.copy()
        uncertain=phase[boundary]
        for shift in (-tol,tol):
            upper+=np.bincount(np.floor(uncertain+shift).astype(int)%bins,minlength=bins)
        counts=np.asarray(given['phase_counts'])
        check('phase_counts',bool(counts.sum()==len(t) and np.all(counts>=lower) and np.all(counts<=upper)),obsid=obs)
        expected_exposure=exact_exposure(v['clock'](intervals,cfg['epoch_tdb_mjd']),f,d,bins)
        err=float(np.max(abs(np.asarray(given['phase_exposure_tdb_s'])-expected_exposure)))
        check('phase_exposure',err<=5e-5,obsid=obs,max_error_s=err)
    power=float(2*np.sum(abs(total)**2)/count)
    check('coherence',power>=.99*case['verified_reference_power'] and abs(out['coherent_power']-power)<=max(.2,.001*power),power=power,reference=case['verified_reference_power'])
    low,high=cfg['pi_range'];mask=held['native']&(held['pi']>=low)&(held['pi']<high)
    if cfg['detector_ids'] is not None:
        mask&=np.isin(held['det'],cfg['detector_ids'])
    offset=float(abs(np.angle(waves(held['bary'][mask],f,d)[0]*total[0].conjugate())/(2*np.pi)))
    check('predictive_consistency',offset<=.08,phase_cycles=offset,development_calibrated=True)


def grade():
    raw=submission('/app/analyze.py')
    if raw is None:
        return [{'name':'source artifact','group':'submission','passed':False}]
    cfg=json.loads((DATA/'fit.json').read_text())
    cases=json.loads((PRIVATE/'cases.json').read_text())
    expected=catalog(DATA)
    paths={(v['obsid'],v['kind']):v['path'] for v in expected.values()}
    visits={obs:load_visit(paths[obs,'EVENTS'],paths[obs,'ORBIT'],obs,cfg['epoch_tdb_mjd']) for obs in cfg['visits']}
    held=load_visit(PRIVATE/'1013010103.events.fits.gz',PRIVATE/'1013010103.orb.gz','1013010103',cfg['epoch_tdb_mjd'])
    checks=[]
    with tempfile.TemporaryDirectory(prefix='nicer-archive-verifier-') as tmp:
        tmp=Path(tmp);tmp.chmod(0o755)
        program=tmp/'candidate.py';program.write_bytes(raw);program.chmod(0o444)
        for name,case in cases.items():
            def check(group,passed,**extra):
                checks.append({'name':name+'-'+group,'group':group,'passed':bool(passed),**extra})
            current={**cfg,**case['config']}
            inputs=DATA
            if case.get('rename_products'):
                inputs=tmp/'renamed-data';products=inputs/'products';products.mkdir(parents=True)
                for i,meta in enumerate(reversed(list(expected.values()))):
                    os.link(meta['path'],products/f'archive-product-{i:02d}.fits.gz')
                os.link(DATA/'de421.bsp',inputs/'de421.bsp')
                (inputs/'products.json').write_text((DATA/'products.json').read_text())
            audit_expected=catalog(inputs)
            work=tmp/name;work.mkdir();os.chown(work,65534,65534)
            config=work/'config.json';config.write_text(json.dumps(current));out=work/'out.json'
            code,stdout,stderr=child([str(program),'--data',str(inputs),'--config',str(config),'--out',str(out)],cwd=work,scratch=work,timeout=420)
            (Path('/logs/verifier')/(name+'.stdout')).write_bytes(stdout)
            (Path('/logs/verifier')/(name+'.stderr')).write_bytes(stderr)
            try:
                if code:
                    raise ValueError('candidate exited with '+str(code))
                report=parse(submission(out),current)
            except (ValueError,OSError) as error:
                check('format',False,error=str(error)[:200]);continue
            check('format',True)
            validate(report,visits,held,current,case,audit_expected,check)
    return checks


if __name__=='__main__':
    result(grade())
