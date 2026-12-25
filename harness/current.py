"""Build and validate the two selected tasks without model API calls."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import gzip
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
TASKS=('fsspec-repository-repair','nicer-archive-timing')


def save(path,data):
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(data,indent=2)+'\n');temp.replace(path)


def fingerprint(task):
    return {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT/'tasks'/task).rglob('*')) if p.is_file()
            and '__pycache__' not in p.parts and 'wheels' not in p.parts}


def runtime_fingerprint():
    runtime_paths=[ROOT/'run.sh', ROOT/'harness/run.sh', *sorted((ROOT/'harness').rglob('*.py')), ROOT/'harness/science-wheels.json', ROOT/'harness/offline-compose.yaml', ROOT/'harness/security/offline_probe.sh', ROOT/'tools/rle/owned_session.py', ROOT/'harness/agent-config/matched.json', ROOT/'harness/agent-config/mini-swe-agent-runtime.tgz', ROOT/'harness/agent-config/mini-swe-agent-runtime.sha256', *sorted((ROOT/'harness/agent-config').glob('*.yaml')), *sorted((ROOT/'harness/agent-config').glob('*.source.json'))]
    runtime_paths=[p for p in runtime_paths if '__pycache__' not in p.parts]
    return {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in runtime_paths}


def parse_trial(path,task):
    record=json.loads(path.read_text());directory=path.parent
    rewards=(record.get('verifier_result') or {}).get('rewards') or {}
    value=rewards.get('reward');exception=record.get('exception_info') or {}
    valid=bool(not exception and record.get('reward_valid') is True
               and record.get('verifier_environment_mode')=='separate'
               and type(value) in (int,float) and math.isfinite(value))
    row={'trial':directory.name,'valid':valid,'reward':value if valid else None,
         'exception':exception.get('exception_type'),'started_at':record.get('started_at'),
         'finished_at':record.get('finished_at')}
    if task==TASKS[0]:
        file=directory/'verifier/eval.json';detail=json.loads(file.read_text()) if file.exists() else {}
        valid=bool(valid and rewards.get('grader_failed')==0 and detail.get('score')==value
                   and detail.get('oracle') is False)
        attested=directory/'verifier/verifier-inputs.json'
        proof=json.loads(attested.read_text()) if attested.exists() else {}
        expected={str(p.relative_to(ROOT/'tasks'/task/'tests')):hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (ROOT/'tasks'/task/'tests').rglob('*') if p.is_file() and '__pycache__' not in p.parts}
        valid=bool(valid and proof.get('verified') is True and proof.get('files')==expected)
        row['verifier_inputs_verified']=proof.get('verified') is True and proof.get('files')==expected
        items=detail.get('subtasks',[])
        row['software']={'resolved':detail.get('n_resolved'),'partial':detail.get('n_partial'),
                         'total':detail.get('n_subtasks'),'ordinary_submission':detail.get('oracle') is False,
                         'native_regressions':detail.get('regressions',[])}
        for kind in ('f2p','p2p'):
            row['software'][kind]={status:len({n for x in items for n in x.get(kind+'_'+status,[])})
                                  for status in ('passed','failed')}
        visible=detail.get('visible_tests',{})
        baseline=json.loads(gzip.decompress((ROOT/'tasks'/task/'tests/base_tests.json.gz').read_bytes()))['passing']
        row['software']['native_baseline_total']=len(baseline)
        row['software']['native_passed']=sum(visible.get(n)=='passed' for n in baseline)
        row['software']['native_observed_passed']=sum(x=='passed' for x in visible.values())
    else:
        file=directory/'verifier/details.json';detail=json.loads(file.read_text()) if file.exists() else {}
        valid=bool(valid and detail.get('reward')==value)
        checks=detail.get('checks',[]);groups={}
        for c in checks:
            g=groups.setdefault(c['group'],{'passed':0,'total':0});g['total']+=1;g['passed']+=int(c['passed'])
        row['science']={'passed':sum(c['passed'] for c in checks),'total':len(checks),'groups':groups}
    row['valid']=valid
    if not valid:row['reward']=None
    return row


def run_job(out,task,backend,name,agent,count,expected):
    directory=out/task;directory.mkdir(exist_ok=True)
    env=os.environ.copy();env.update(TB_CURRENT_TASK=str(ROOT/'tasks'/task),TB_CURRENT_CONTROL=name,
        TB_NETWORK_RECEIPTS=str(out/'network-receipts'),NICER_OFFLINE_RECEIPTS=str(out/'network-receipts'))
    adapter={'docker':'harness.reviewer_docker:OfflineDocker',
             'rle':'harness.software_environment:SoftwareRLE' if task==TASKS[0]
                   else 'harness.science_environment:ScienceRLE'}[backend]
    command=['harbor','run','-p',str(ROOT/'tasks'/task),'-e',adapter,'-a',agent,'-k',str(count),
             '-n',str(min(count,2)),'-r','0','-o',str(directory),'--job-name',name]
    if name=='terminal-preflight':command.append('--disable-verification')
    print('Starting',task,name,flush=True)
    with (directory/(name+'.log')).open('w') as log:
        result=subprocess.run(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
    if name=='terminal-preflight':
        rows=[]
        for p in sorted((directory/name).glob('*/result.json')):
            data=json.loads(p.read_text());probe=p.parent/'agent/preflight.json'
            proof=json.loads(probe.read_text()) if probe.exists() else {}
            ok=not data.get('exception_info') and proof.get('return_code')==0 and 'REAL_TERMINAL_READY' in proof.get('stdout','')
            rows.append({'trial':p.parent.name,'valid':ok,'preflight_only':True,'reward':None})
        complete=result.returncode==0 and len(rows)==count and all(x['valid'] for x in rows)
        print('Finished',task,name,'complete',complete,flush=True)
        return {'task':task,'name':name,'complete':complete,'exit':result.returncode,'trials':rows}
    rows=[parse_trial(p,task) for p in sorted((directory/name).glob('*/result.json'))]
    def accepts(row):
        return row['valid'] and (0<=row['reward']<1 if expected=='partial' else row['reward']==expected)
    complete=result.returncode==0 and len(rows)==count and all(accepts(row) for row in rows)
    print('Finished',task,name,'complete',complete,[(r['valid'],r['reward']) for r in rows],flush=True)
    return {'task':task,'name':name,'complete':complete,'exit':result.returncode,'trials':rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',choices=TASKS,action='append')
    parser.add_argument('--backend',choices=('docker','rle'),default=os.getenv('BENCH_BACKEND','rle' if os.getenv('V3_RLE_CREDENTIALS') else 'docker'))
    parser.add_argument('--out',type=Path)
    parser.add_argument('--concurrency',type=int,default=2)
    parser.add_argument('--full-audit',action='store_true')
    args=parser.parse_args()
    if sys.version_info<(3,12):parser.error('Use Python 3.12 and install requirements.txt; BENCH_PYTHON can select it.')
    if shutil.which('harbor') is None:parser.error('Harbor CLI missing; install requirements.txt in the active Python environment.')
    if args.concurrency<1:parser.error('concurrency must be positive')
    from harness.prepare_agent import prepare
    engine=prepare()
    os.environ['PYTHONPATH']=str(ROOT)+':'+str(engine)
    selected=list(dict.fromkeys(args.task or TASKS))
    if TASKS[1] in selected:
        from harness.dependencies import stage
        wheels=Path(os.environ.get('V3_WHEELS',ROOT/'vendor/science-wheels')).resolve()
        stage(wheels,False);os.environ['V3_WHEELS']=str(wheels)
        if args.backend=='docker':
            destination=ROOT/'tasks'/TASKS[1]/'environment/wheels';destination.mkdir(exist_ok=True)
            for p in (wheels/'science').glob('*.whl'):shutil.copyfile(p,destination/p.name)
    if args.backend=='rle':
        for name in ('V3_RLE_CREDENTIALS','V3_COMPANY_HARBOR'):
            if not os.environ.get(name):parser.error('Set '+name+' to the authorized host-side configuration; see README.md.')
    else:
        os.environ.setdefault('DOCKER_BUILDKIT','0')
    out=(args.out or ROOT/'runs'/datetime.now(timezone.utc).strftime('current-%Y%m%dT%H%M%S%fZ')).resolve()
    out.mkdir(parents=True,exist_ok=False)
    files={task:fingerprint(task) for task in selected}
    runtime=runtime_fingerprint()
    summary={'complete':False,'backend':args.backend,'task_files':files,'runtime_files':runtime,'jobs':[],
             'started_at':datetime.now(timezone.utc).isoformat(),'model_requests':0}
    save(out/'summary.json',summary)
    for task in selected:
        answer=subprocess.run(['harbor','lint',str(ROOT/'tasks'/task),'--json'],capture_output=True,cwd=ROOT)
        (out/(task+'-lint.json')).write_bytes(answer.stdout)
        if answer.returncode or json.loads(answer.stdout):raise RuntimeError('Harbor lint failed for '+task)
    specs=[]
    for task in selected:
        specs.extend((task,name,agent,count,expected) for name,agent,count,expected in
                     [('oracle','oracle',2,1),('nop','nop',1,0)])
        if task==TASKS[0]:
            specs.append((task,'terminal-preflight','harness.agents:SoftwarePreflight',1,None))
            specs.extend((task,name,'harness.controls:SoftwareControl',1,expected) for name,expected in
                         [('marker-forgery',0),('forged-reward',0),('framework-tampering',0),('incomplete-repair','partial')])
        else:
            names=['uniform','wrong-orbit','duplicate','ignore-windows','ignore-timezero','forge-only','equivalent-copy','equivalent-fit'] if args.full_audit else ['uniform']
            specs.extend((task,name,'harness.controls:ScienceControl',1,int(name.startswith('equivalent'))) for name in names)
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        pending=[pool.submit(run_job,out,t,args.backend,n,a,c,e) for t,n,a,c,e in specs]
        for future in as_completed(pending):
            try:summary['jobs'].append(future.result())
            except Exception as e:summary['jobs'].append({'complete':False,'error_type':type(e).__name__,'message':str(e)})
            save(out/'summary.json',summary)
    summary['task_files_unchanged']=files=={t:fingerprint(t) for t in selected}
    summary['runtime_files_unchanged']=all(p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()==runtime[str(p.relative_to(ROOT))] for p in runtime_paths)
    summary['complete']=all(j['complete'] for j in summary['jobs']) and summary['task_files_unchanged'] and summary['runtime_files_unchanged']
    summary['finished_at']=datetime.now(timezone.utc).isoformat();save(out/'summary.json',summary)
    print('Summary',out/'summary.json','complete',summary['complete'],flush=True)
    return 0 if summary['complete'] else 1


if __name__=='__main__':raise SystemExit(main())
