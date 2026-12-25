"""One fallback only after a recorded transport failure; never retry a solver score."""
from pathlib import Path
import json,os,sys,hashlib,subprocess,time
from datetime import datetime,timezone
base=Path('/home/disk3/chenyizhu/tb-current-acceptance-jZOm0c');root=base/'gpt-retry-repo';previous=base/'official-yaml-repo/runs/official-matched-models/fsspec-repository-repair-gpt-6.2-sol-replacement-2/fsspec-repository-repair__4CiAZQC/result.json'
runtime=Path('/home/users/chenyizhu/benchmarks/tb-cross-domain.64bs2pWt');binary=runtime/'final-clean/.venv/bin'
os.environ.update(PATH=str(binary)+':/usr/local/bin:/usr/bin:/bin',PYTHONPATH=str(root),BENCH_RLE_CREDENTIALS=str(runtime/'runtime.private.json'),BENCH_COMPANY_HARBOR=str(runtime/'private-runtime/company-harbor/src'),BENCH_WHEELS='/dev/shm/takehome-v3-wheels',BENCH_KEY_ENV='DUCC_AUTH_TOKEN',HARBOR_TELEMETRY='0',PYTHONDONTWRITEBYTECODE='1',LITELLM_LOCAL_MODEL_COST_MAP='True')
sys.path.insert(0,str(root))
from harness.prepare_agent import prepare
from harness.current import parse_trial,fingerprint,runtime_fingerprint
engine=prepare();os.environ['PYTHONPATH']=str(root)+':'+str(engine)
gate=json.loads((root/'runs/retry-control-gate.json').read_text());task='fsspec-repository-repair'
assert gate['complete'] and fingerprint(task)==gate['task_files'][task]
assert all(hashlib.sha256((root/n).read_bytes()).hexdigest()==v for n,v in gate['runtime_files'].items())
receipt=root/'runs/retry-fallback.json'
record={'started_at':datetime.now(timezone.utc).isoformat(),'status':'waiting_for_existing_gpt','previous_result':str(previous),'request_retries':2,'sdk_retries':0,'maximum_new_trials':1,'scope':'Transport errors only; normal final score including zero never triggers another trial','source_gate_sha256':hashlib.sha256((root/'runs/retry-control-gate.json').read_bytes()).hexdigest()}
def save():receipt.write_text(json.dumps(record,indent=2)+'\n')
save();print('Retry-enabled frozen adapter is ready; monitoring existing GPT without interruption',flush=True)
for _ in range(13*60*12):
 if previous.exists():
  try:result=json.loads(previous.read_text());break
  except ValueError:pass
 time.sleep(5)
else:
 record['status']='monitor_deadline';save();raise SystemExit(1)
exception=result.get('exception_info') or {};message=exception.get('exception_message','');trace=exception.get('exception_traceback','')
transient=bool(exception and ('harness/model_gateway.py' in trace) and (exception.get('exception_type') in ('KeyError','StreamProtocolError','ReadTimeout','ReadError','RemoteProtocolError','ConnectError') or any(s in message for s in ('HTTP 408','HTTP 429','HTTP 500','HTTP 502','HTTP 503','HTTP 504','stream error','Incomplete model stream'))))
record.update(previous_exception=exception.get('exception_type'),previous_finished_at=result.get('finished_at'))
if not transient:
 record['status']='original_finished_no_transport_fallback';save();print('Existing GPT finished; no additional trial launched',flush=True);raise SystemExit(0)
assert os.getenv('DUCC_AUTH_TOKEN'),'Authorized model environment unavailable'
assert all(hashlib.sha256((root/n).read_bytes()).hexdigest()==v for n,v in gate['runtime_files'].items())
out=root/'runs/matched-models';out.mkdir(exist_ok=True);name=task+'-gpt-6.2-sol-transport-retry';assert not (out/name).exists()
record.update(status='retry_enabled_trial_running',job=name);save();os.environ['NICER_OFFLINE_RECEIPTS']=str(out/'network-receipts')
command=['harbor','run','-p',str(root/'tasks'/task),'-e','harness.software_environment:SoftwareRLE','-a','harness.agents:SoftwareMiniSWE','-m','gpt-6.2-sol','-k','1','-n','1','-r','0','-o',str(out),'--job-name',name]
with (out/(name+'.log')).open('w') as stream:completed=subprocess.run(command,cwd=root,stdout=stream,stderr=subprocess.STDOUT)
record.update(status='job_finished',exit_code=completed.returncode,finished_at=datetime.now(timezone.utc).isoformat(),results=[parse_trial(p,task) for p in sorted((out/name).glob('*/result.json'))]);save();print('Retry-enabled trial finished',flush=True)
