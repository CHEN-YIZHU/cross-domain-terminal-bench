"""Check preregistered validation photons against previously frozen spin models."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle,'sha256').hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',required=True,type=Path)
    parser.add_argument('--training-data',required=True,type=Path)
    parser.add_argument('--observation',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    args=parser.parse_args();task=args.task.resolve();new=args.observation.resolve()
    source=json.loads((new/'source-receipt.json').read_text())
    frozen_path=new/'frozen-training-models.json'
    if digest(frozen_path)!=source['frozen_training_models_sha256']:
        raise ValueError('Frozen training model receipt changed')
    if digest(new/'1013010106.events.fits.gz')!=source['derived_sha256'] or digest(new/'1013010106.orb.gz')!=source['orbit_sha256']:
        raise ValueError('Prospective input checksum mismatch')
    frozen=json.loads(frozen_path.read_text())
    sys.path.insert(0,str(task/'tests'))
    spec=importlib.util.spec_from_file_location('prospective_independent_judge',task/'tests/grade.py')
    grade=importlib.util.module_from_spec(spec);spec.loader.exec_module(grade)
    grade.DATA=args.training_data.resolve()
    cfg=json.loads((task/'environment/fit.json').read_text())
    cases=json.loads((task/'tests/holdout/cases.json').read_text())
    files=grade.catalog(grade.DATA)
    paths={(v['obsid'],v['kind']):v['path'] for v in files.values()}
    visits={obs:grade.load_visit(paths[obs,'EVENTS'],paths[obs,'ORBIT'],obs,cfg['epoch_tdb_mjd']) for obs in cfg['visits']}
    validation=grade.load_visit(new/'1013010106.events.fits.gz',new/'1013010106.orb.gz','1013010106',cfg['epoch_tdb_mjd'])
    results={}
    for name,case in cases.items():
        current={**cfg,**case['config']}
        frequency,derivative=frozen['training_models'][name]
        training=np.concatenate([grade.select(visits[obs],current,obs)[0] for obs in cfg['visits']])
        train_wave=grade.waves(training,frequency,derivative)[0]
        low,high=current['pi_range']
        mask=validation['native']&(validation['pi']>=low)&(validation['pi']<high)
        if current['detector_ids'] is not None:
            mask&=np.isin(validation['det'],current['detector_ids'])
        times=validation['bary'][mask]
        wave=grade.waves(times,frequency,derivative)[0]
        power=float(2*abs(wave)**2/len(times))
        difference=float(np.angle(wave*train_wave.conjugate())/(2*np.pi))
        eligible=power>=25
        results[name]={'events':len(times),'frequency_hz':frequency,'derivative_hz_per_s':derivative,
                       'first_harmonic_rayleigh_power':power,'phase_difference_cycles':difference,
                       'eligible_signal':eligible,'within_preregistered_0_08_cycles':abs(difference)<=.08,
                       'approx_phase_standard_error_cycles':float(1/(2*np.pi*np.sqrt(power))) if power>0 else None}
        print(name,results[name],flush=True)
    report={'observation':'1013010106','training_models_refitted':False,'official_scores_changed':False,
            'preregistration_sha256':source['preregistration_sha256'],
            'frozen_training_models_sha256':digest(frozen_path),'source_sha256':source['event_sha256'],
            'independent_clock':'PINT 1.1.1; frozen training parameters; original event and orbit epochs',
            'cases':results}
    args.out.write_text(json.dumps(report,indent=2)+'\n')


if __name__=='__main__':
    main()
