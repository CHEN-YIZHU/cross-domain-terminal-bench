from pathlib import Path
import os,json,re,tarfile,hashlib,io,argparse
from datetime import datetime,timezone
parser=argparse.ArgumentParser(description='Collect finalized Harbor trials, preserving valid failures and infrastructure exceptions.')
parser.add_argument('--science-runs', type=Path, required=True)
parser.add_argument('--software-runs', type=Path, required=True)
parser.add_argument('--out', type=Path, required=True)
parser.add_argument('--include-active', action='store_true', help='Collect explicitly labelled point-in-time snapshots of active trials.')
args=parser.parse_args()
OUT=args.out; OUT.mkdir(parents=True, exist_ok=True)
roots={'science':args.science_runs,'software':args.software_runs}
secrets=[v.encode() for k,v in os.environ.items() if re.search(r'(TOKEN|SECRET|API_KEY|AUTH)',k,re.I) and len(v)>12]
status={}; receipts={}
for kind,root in roots.items():
 rows=[]; records=[]; redactions=[]
 for trial in sorted(root.glob('*/*')):
  if not trial.is_dir() or not (trial/'config.json').exists():continue
  result=json.loads((trial/'result.json').read_text()) if (trial/'result.json').exists() else None
  events=[]
  if (trial/'agent/observable.jsonl').exists():
   for line in (trial/'agent/observable.jsonl').read_text().splitlines():
    try:events.append(json.loads(line))
    except ValueError:pass
  finish=next((e for e in reversed(events) if e.get('event')=='finish'),None)
  exc=(result or {}).get('exception_info')
  row={'trial':trial.name,'job':trial.parent.name,'directory':str(trial),'result_written':result is not None,'completed_valid':bool(result and not exc and finish and result.get('reward_valid') is True and result.get('verifier_environment_mode')=='separate'),'finish':finish,'commands':sum(e.get('event')=='command' for e in events),'exception':exc.get('exception_type') if exc else None,'exception_message':exc.get('exception_message') if exc else None}
  row['reward']=((result or {}).get('verifier_result') or {}).get('rewards',{}).get('reward') if row['completed_valid'] else None
  row['served_models']=sorted(set(e.get('served_model',e.get('served',e.get('model'))) for e in events if e.get('event') in ('assistant','response') and isinstance(e.get('served_model',e.get('served',e.get('model'))),str)))
  if result:
   row['started_at']=result.get('started_at');row['finished_at']=result.get('finished_at');row['agent_result']=result.get('agent_result')
  detail=trial/'verifier/details.json'
  if detail.exists():
   d=json.loads(detail.read_text());groups={}
   for c in d['checks']:
    g=groups.setdefault(c['group'],{'passed':0,'total':0});g['passed']+=int(c['passed']);g['total']+=1
   row['science']={'passed':sum(bool(c['passed']) for c in d['checks']),'total':len(d['checks']),'groups':groups}
  ev=trial/'verifier/eval.json'
  if ev.exists():
   d=json.loads(ev.read_text()); row['software']={k:d.get(k) for k in ['score','n_subtasks','n_resolved','n_partial','visible_ok','regressions','oracle']}
  rows.append(row)
  # Active files are point-in-time evidence and never treated as completed results.
  if not result and not args.include_active:continue
  generated=[]
  for patch in trial.glob('artifacts/**/*.patch'):
   for block in patch.read_bytes().split(b'diff --git '):
    if b'jupyter_cookie_secret' in block.split(b'\n',1)[0]:
     generated.extend(line[1:].strip() for line in block.splitlines() if line.startswith(b'+') and not line.startswith(b'+++') and len(line[1:].strip())>=16)
  for p in sorted(trial.rglob('*')):
   if not p.is_file() or p.is_symlink():continue
   rel=p.relative_to(trial)
   if rel.parts[0] not in ('agent','verifier','artifacts') and str(rel) not in ('result.json','config.json','trial.log','lock.json','exception.txt'):continue
   if '__pycache__' in rel.parts or p.suffix=='.pyc':continue
   b=p.read_bytes(); original_digest=hashlib.sha256(b).hexdigest()
   for value in secrets:
    if value in b:raise RuntimeError('Credential scan failed: '+str(p.relative_to(root)))
   if re.search(rb'(?:api[_-]?key|authorization)\s*[=:]\s*[\x22\x27](?:Bearer\s+)?[A-Za-z0-9_-]{24,}',b,re.I):
    raise RuntimeError('Literal credential pattern requires review: '+str(p.relative_to(root)))
   for value in generated:b=b.replace(value,b'[REDACTED_GENERATED_RUNTIME_SECRET]')
   if hashlib.sha256(b).hexdigest()!=original_digest:redactions.append({'file':str(p.relative_to(root)),'original_sha256':original_digest,'reason':'Generated notebook runtime secret; source and grading remain unchanged'})
   records.append((str(p.relative_to(root)),b))
 path=OUT/(kind+('-snapshot-evidence.tgz' if args.include_active else '-completed-evidence.tgz'))
 if redactions:records.append(('REDACTIONS.json',(json.dumps(redactions,indent=2)+'\n').encode()))
 manifest={n:hashlib.sha256(b).hexdigest() for n,b in records}
 with tarfile.open(path,'w:gz') as t:
  for n,b in records+[('FILES-SHA256.json',(json.dumps(manifest,indent=2)+'\n').encode())]:
   info=tarfile.TarInfo(n);info.size=len(b);info.mode=0o600;info.mtime=0;t.addfile(info,io.BytesIO(b))
 status[kind]={'directory':str(root),'checked_at_utc':datetime.now(timezone.utc).isoformat(),'trials':rows}
 receipts[kind]={'archive':path.name,'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'files':len(records),'finalized_trials':sum(x['result_written'] for x in rows),'valid_trials':sum(x['completed_valid'] for x in rows),'credential_scan':'passed','manifest':'FILES-SHA256.json','includes_active_snapshots':args.include_active}
(OUT/'status.json').write_text(json.dumps(status,indent=2)+'\n')
(OUT/'receipts.json').write_text(json.dumps(receipts,indent=2)+'\n')
print(json.dumps(receipts,indent=2))
