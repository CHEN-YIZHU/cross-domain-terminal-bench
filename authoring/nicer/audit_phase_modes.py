"""Audit competing training-only phase modes without using model submissions."""

import argparse
import importlib.util
import json
from pathlib import Path
import sys
import time

import numpy as np
from scipy.optimize import minimize


def modes(times,cfg):
    scale=np.array([1e-5,1e-10])
    center=np.array([np.mean(cfg['frequency_range_hz']),np.mean(cfg['derivative_range_hz_per_s'])])
    bounds=(np.column_stack((cfg['frequency_range_hz'],cfg['derivative_range_hz_per_s']))-center)/scale
    labels,inverse=np.unique(np.floor(times/8).astype(np.int64),return_inverse=True)
    knots=(labels+.5)*8
    x=np.linspace(*bounds[:,0],401);y=np.linspace(*bounds[:,1],201)
    base=np.exp(2j*np.pi*np.remainder(center[0]*times+.5*center[1]*times**2,1))
    sketch=np.zeros((len(x),len(y)))
    for h in (1,2):
        wave=base**h
        moment=np.bincount(inverse,weights=wave.real)+1j*np.bincount(inverse,weights=wave.imag)
        a=np.exp(2j*np.pi*h*scale[0]*np.outer(x,knots))
        b=np.exp(1j*np.pi*h*scale[1]*np.outer(knots**2,y))
        sketch+=abs((a*moment)@b)**2
    basis=2*np.pi*np.array([times*scale[0],.5*times**2*scale[1]])
    def objective(delta):
        wave=base*np.exp(1j*(delta@basis));second=wave**2
        first,last=wave.sum(),second.sum()
        power=2/len(times)*(abs(first)**2+abs(last)**2)
        gradient=4/len(times)*np.real(first.conjugate()*(1j*(basis@wave))+last.conjugate()*(2j*(basis@second)))
        return -float(power),-gradient
    seeds=[];solutions=[]
    radius=3*np.array([x[1]-x[0],y[1]-y[0]])
    for rank in np.argsort(sketch,axis=None)[::-1]:
        i,j=np.unravel_index(rank,sketch.shape)
        if any(abs(i-a)<=7 and abs(j-b)<=7 for a,b in seeds):
            continue
        seeds.append((i,j));seed=np.array([x[i],y[j]])
        lower=np.maximum(bounds[0],seed-radius);upper=np.minimum(bounds[1],seed+radius)
        fit=minimize(objective,seed,jac=True,bounds=list(zip(lower,upper)),method='L-BFGS-B',options={'maxiter':60,'ftol':1e-12})
        f,d=center+scale*fit.x
        solution={'frequency_hz':float(f),'derivative_hz_per_s':float(d),'power':-float(fit.fun)}
        if not any(abs(f-s['frequency_hz'])<2e-8 and abs(d-s['derivative_hz_per_s'])<2e-13 for s in solutions):
            solutions.append(solution)
        if len(seeds)==24:
            break
    return sorted(solutions,key=lambda x:-x['power'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--task',required=True,type=Path);p.add_argument('--data',required=True,type=Path)
    p.add_argument('--prospective',required=True,type=Path);p.add_argument('--out',required=True,type=Path)
    args=p.parse_args();task=args.task.resolve();data=args.data.resolve()
    sys.path.insert(0,str(task/'tests'))
    spec=importlib.util.spec_from_file_location('independent_mode_judge',task/'tests/grade.py')
    grade=importlib.util.module_from_spec(spec);spec.loader.exec_module(grade);grade.DATA=data
    cfg=json.loads((task/'environment/fit.json').read_text());cases=json.loads((task/'tests/holdout/cases.json').read_text())
    files=grade.catalog(data);paths={(x['obsid'],x['kind']):x['path'] for x in files.values()}
    visits={obs:grade.load_visit(paths[obs,'EVENTS'],paths[obs,'ORBIT'],obs,cfg['epoch_tdb_mjd']) for obs in cfg['visits']}
    held={}
    for obs,directory in [('1013010103',task/'tests/holdout'),('1013010106',args.prospective)]:
        held[obs]=grade.load_visit(directory/(obs+'.events.fits.gz'),directory/(obs+'.orb.gz'),obs,cfg['epoch_tdb_mjd'])
    result={'optimization_uses_validation_photons':False,'grid':[401,201],'time_bin_s':8,'seeds':24,'cases':{}}
    for name,case in cases.items():
        started=time.monotonic();current={**cfg,**case['config']}
        train=np.concatenate([grade.select(visits[obs],current,obs)[0] for obs in cfg['visits']])
        solutions=modes(train,current)
        for solution in solutions:
            f,d=solution['frequency_hz'],solution['derivative_hz_per_s']
            a=grade.waves(train,f,d)[0]
            solution['phase_residuals_cycles']={}
            for obs,v in held.items():
                low,high=current['pi_range'];mask=v['native']&(v['pi']>=low)&(v['pi']<high)
                if current['detector_ids'] is not None:mask&=np.isin(v['det'],current['detector_ids'])
                b=grade.waves(v['bary'][mask],f,d)[0]
                solution['phase_residuals_cycles'][obs]=float(abs(np.angle(b*a.conjugate())/(2*np.pi)))
            solution['power_fraction_of_best']=solution['power']/solutions[0]['power']
        near=[s for s in solutions if s['power_fraction_of_best']>=.99]
        result['cases'][name]={'solutions':solutions,'near_optimal_modes':len(near),
                              'near_optimal_development_failures':sum(s['phase_residuals_cycles']['1013010103']>.08 for s in near),
                              'seconds':time.monotonic()-started}
        print(name,'near-optimal',len(near),'development failures',result['cases'][name]['near_optimal_development_failures'],flush=True)
        args.out.write_text(json.dumps(result,indent=2)+'\n')


if __name__=='__main__':
    main()
