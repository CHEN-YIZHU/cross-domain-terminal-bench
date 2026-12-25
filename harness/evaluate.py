"""Run matched fresh model contexts only after the exact current controls pass."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
from harness.current import ROOT,TASKS,fingerprint,parse_trial,save
from harness.prepare_agent import prepare

MODELS={'gpt-6.2-sol':'gpt-6.2-sol','deepseek-v4.1-flash':'deepseek-v4.1-flash-1017'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--controls',required=True,type=Path)
    p.add_argument('--task',choices=TASKS,action='append')
    p.add_argument('--out',required=True,type=Path)
    p.add_argument('--concurrency',type=int,default=2)
    a=p.parse_args();gate=json.loads(a.controls.read_text());tasks=a.task or list(TASKS)
    if not gate.get('complete'):raise SystemExit('The exact current control gate must pass before model calls.')
    if any(gate['task_files'].get(t)!=fingerprint(t) for t in tasks):raise SystemExit('Task differs from the accepted control gate.')
    runtime=gate['runtime_files']
    def frozen():
        return all((ROOT/n).is_file() and hashlib.sha256((ROOT/n).read_bytes()).hexdigest()==v for n,v in runtime.items()) and all(gate['task_files'][t]==fingerprint(t) for t in tasks)
    if not frozen():raise SystemExit('Runtime differs from the accepted control gate.')
    engine=prepare()
    out=a.out.resolve();out.mkdir(parents=True,exist_ok=False);lock=threading.Lock()
    summary={'complete':False,'task_files':{t:gate['task_files'][t] for t in tasks},'runtime_files':runtime,
             'agent':'mini-SWE-agent 2.4.6','models':MODELS,
             'budget':{'steps':1000,'wall_seconds':43200,'max_tokens':128000,'bash_seconds':120,'sdk_retries':0},
             'network':'RLE no-network; software supports local socket tests; science denies socket() in worker',
             'started_at':datetime.now(timezone.utc).isoformat(),'jobs':[]}
    save(out/'summary.json',summary)
    def evaluate(cell):
        task,model=cell;needed=2
        for wave in range(4):
            if (out/'STOP').exists():return False
            if not frozen():raise RuntimeError('Frozen task or runtime changed')
            name=task+'-'+model+'-wave-'+str(wave)
            backend='harness.software_environment:SoftwareRLE' if task==TASKS[0] else 'harness.science_environment:ScienceRLE'
            agent='harness.agents:SoftwareMiniSWE' if task==TASKS[0] else 'harness.agents:ScienceMiniSWE'
            command=['harbor','run','-p',str(ROOT/'tasks'/task),'-e',backend,'-a',agent,'-m',model,
                     '-k',str(needed),'-n','1','-r','0','-o',str(out),'--job-name',name]
            env=os.environ.copy();env['NICER_OFFLINE_RECEIPTS']=str(out/'network-receipts');env['PYTHONPATH']=str(ROOT)+':'+str(engine)
            print('Starting',name,flush=True)
            with (out/(name+'.log')).open('w') as stream:r=subprocess.run(command,cwd=ROOT,env=env,stdout=stream,stderr=subprocess.STDOUT)
            rows=[]
            for path in sorted((out/name).glob('*/result.json')):
                row=parse_trial(path,task);f=path.parent/'agent/observable.jsonl'
                events=[json.loads(s) for s in f.read_text().splitlines()] if f.exists() else []
                finish=next((x for x in events if x.get('event')=='finish'),None)
                served=sorted({x['model'] for x in events if x.get('event')=='assistant'})
                preflight=path.parent/'agent/preflight.json';probe=json.loads(preflight.read_text()) if preflight.exists() else {}
                row.update(finish=finish,served_models=served,preflight_passed=probe.get('return_code')==0 and 'REAL_TERMINAL_READY' in probe.get('stdout',''))
                row['valid']=bool(row['valid'] and finish and served==[MODELS[model]] and row['preflight_passed'])
                if not row['valid']:row['reward']=None
                exception=json.loads(path.read_text()).get('exception_info') or {}
                message=exception.get('exception_message','')
                row['permanent_service_error']=any(x in message for x in ('HTTP 400','HTTP 401','HTTP 403','Unexpected served model ID'))
                needed-=int(row['valid']);rows.append(row)
            with lock:
                summary['jobs'].append({'name':name,'task':task,'model':model,'exit':r.returncode,'trials':rows});save(out/'summary.json',summary)
            print('Finished',name,[(x['valid'],x['reward']) for x in rows],'needed',needed,flush=True)
            if any(x.get('permanent_service_error') for x in rows):
                print('Stopped permanent model route/authentication error',name,flush=True)
                return False
            if needed==0:return True
        return False
    with ThreadPoolExecutor(max_workers=a.concurrency) as pool:complete=list(pool.map(evaluate,[(t,m) for t in tasks for m in MODELS]))
    summary['complete']=all(complete);summary['finished_at']=datetime.now(timezone.utc).isoformat();save(out/'summary.json',summary)
    return 0 if summary['complete'] else 1


if __name__=='__main__':raise SystemExit(main())
