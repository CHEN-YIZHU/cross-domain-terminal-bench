"""Calibrate the independent scientific gate before freezing a NICER candidate."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import time

import numpy as np


def module(path,name):
    spec=importlib.util.spec_from_file_location(name,path)
    loaded=importlib.util.module_from_spec(spec);spec.loader.exec_module(loaded)
    return loaded


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',required=True,type=Path)
    args=parser.parse_args();root=args.task.resolve()
    data=root/'local-public'
    (data/'products').mkdir(parents=True,exist_ok=True)
    with tarfile.open(root/'environment/products.tar') as t:t.extractall(data/'products',filter='data')
    for name in ('fit.json','products.json','de421.bsp'):
        shutil.copyfile(root/'environment'/name,data/name)
    ref=module(root/'solution/analyze.py','archive_oracle')
    sys.path.insert(0,str(root/'tests'))
    grade=module(root/'tests/grade.py','archive_judge')
    grade.DATA=data
    cfg=json.loads((data/'fit.json').read_text())
    expected=grade.catalog(data)
    paths={(v['obsid'],v['kind']):v['path'] for v in expected.values()}
    all_visits={obs:grade.load_visit(paths[obs,'EVENTS'],paths[obs,'ORBIT'],obs,cfg['epoch_tdb_mjd']) for obs in cfg['visits']}
    held=grade.load_visit(root/'tests/holdout/1013010103.events.fits.gz',root/'tests/holdout/1013010103.orb.gz','1013010103',cfg['epoch_tdb_mjd'])
    windows={obs:None for obs in cfg['visits']}
    for obs in ('1013010101','1013010105'):
        v=all_visits[obs];lo,hi=float(v['starts'].min()+2.25),float(v['stops'].max()-3.75);mid=(lo+hi)/2
        windows[obs]=[[lo,mid+4.5],[mid-4.5,hi]]
    cases={'public':{'config':{}},'soft':{'config':{'pi_range':[120,550],'phase_bins':19}},
           'windows_detector0':{'config':{'pi_range':[160,720],'phase_bins':27,'detector_ids':[0],'tt_windows':windows},'rename_products':True}}
    records={}
    for name,case in cases.items():
        start=time.monotonic();current={**cfg,**case['config']}
        config=root/(name+'.config.json');config.write_text(json.dumps(current))
        target=root/(name+'.oracle.json')
        old=sys.argv
        sys.argv=['analyze.py','--data',str(data),'--config',str(config),'--out',str(target)]
        try:ref.main()
        finally:sys.argv=old
        out=grade.parse(target.read_bytes(),current)
        t=np.concatenate([grade.select(all_visits[obs],current,obs)[0] for obs in cfg['visits']])
        f,d=out['frequency_hz'],out['derivative_hz_per_s']
        power=float(2*np.sum(abs(grade.waves(t,f,d))**2)/len(t))
        case['verified_reference_power']=power
        checks=[]
        def check(group,passed,**extra):checks.append({'group':group,'passed':bool(passed),**extra})
        grade.validate(out,all_visits,held,current,case,expected,check)
        records[name]={'checks':checks,'passed':all(c['passed'] for c in checks),'seconds':time.monotonic()-start,'parameters':[f,d],'power':power}
        print(name,records[name]['passed'],power,'failed',[c for c in checks if not c['passed']],flush=True)
    (root/'tests/holdout/cases.json').write_text(json.dumps(cases,indent=2)+'\n')
    (root/'science-calibration.json').write_text(json.dumps(records,indent=2)+'\n')
    if not all(x['passed'] for x in records.values()):
        raise SystemExit('Scientific calibration has failures; do not start model trials')


if __name__=='__main__':
    main()
