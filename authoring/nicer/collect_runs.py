"""Back up an owned evaluation cohort and export credential-scanned evidence."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tarfile
import time


def copy_regular(source,destination):
    destination.mkdir(parents=True,exist_ok=True)
    for path in source.rglob('*'):
        if path.is_symlink() or '__pycache__' in path.parts:
            continue
        target=destination/path.relative_to(source)
        if path.is_dir():
            target.mkdir(exist_ok=True,parents=True)
        elif path.is_file():
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as incoming:
                if not stat.S_ISREG(os.fstat(incoming.fileno()).st_mode):
                    continue
                target.parent.mkdir(parents=True,exist_ok=True)
                with target.open('wb') as outgoing:
                    shutil.copyfileobj(incoming,outgoing,length=1024**2)


def controller_alive(root):
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            args=(path/'cmdline').read_bytes().split(b'\0')
            if b'harness.nicer_archive_eval' in args and str(root/'models').encode() in args:
                return True
        except (OSError,PermissionError):
            continue
    return False


def trials(root):
    rows=[]
    for path in sorted((root/'models').glob('*-wave-*/*/agent/observable.jsonl')):
        trial=path.parent.parent
        events=[json.loads(line) for line in path.read_text().splitlines()]
        finish=next((e for e in events if e['event']=='finish'),None)
        result_path=trial/'result.json'
        result=json.loads(result_path.read_text()) if result_path.exists() else {}
        scores=(result.get('verifier_result') or {}).get('rewards') or {}
        checks=trial/'verifier/details.json'
        details=json.loads(checks.read_text()) if checks.exists() else {}
        preflight=trial/'agent/real-executor-preflight.json'
        probe=json.loads(preflight.read_text()) if preflight.exists() else []
        ready=any(e.get('event')=='terminal' and e.get('returncode')==0 and 'SCIENCE_REAL_EXECUTOR_READY' in e.get('stdout','') for e in probe)
        served=sorted({e['model'] for e in events if e['event']=='assistant'})
        expected='deepseek-v4.1-flash-1017' if trial.parent.name.startswith('deepseek') else 'gpt-6.2-sol'
        valid=bool(ready and finish and served==[expected] and not result.get('exception_info')
                   and result.get('reward_valid') and result.get('verifier_environment_mode')=='separate'
                   and scores.get('reward') in (0,1) and details.get('reward')==scores.get('reward'))
        passed=Counter(c['group'] for c in details.get('checks',[]) if c['passed'])
        touched=Counter(c['group'] for c in details.get('checks',[]))
        rows.append({'trial':trial.name,'model':served,'valid':valid,'reward':scores.get('reward') if valid else None,
                     'exception':(result.get('exception_info') or {}).get('exception_type'),
                     'finish':finish,'commands':sum(e['event']=='command' for e in events),
                     'passed_checks':sum(passed.values()),'observed_checks':sum(touched.values()),
                     'groups':{k:{'passed':passed[k],'observed':touched[k]} for k in touched},
                     'result_written':bool(result)})
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--credentials-json',required=True,type=Path)
    parser.add_argument('--once',action='store_true')
    args=parser.parse_args();root=args.root.resolve();out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False,mode=0o700)
    for name in ('task','harness','tools','tasks','controls','path-fix-preservation'):
        if (root/name).exists():copy_regular(root/name,out/name)
    credentials=json.loads(args.credentials_json.read_text())
    secrets=[str(credentials[k]).encode() for k in ('RLE_API_KEY','OPENAI_API_KEY') if credentials.get(k)]
    secrets += [os.environ[k].encode() for k in ('DUCC_AUTH_TOKEN','DBH_API_KEY') if os.environ.get(k)]
    assert secrets,'Credential scan requires actual credential values, not only patterns'
    copied=set()
    while True:
        rows=trials(root)
        for row in rows:
            if row['result_written'] and row['trial'] not in copied:
                source=next((root/'models').glob('*-wave-*/'+row['trial']))
                copy_regular(source,out/'completed-trials'/source.parent.name/source.name)
                copied.add(row['trial'])
        summary_path=root/'models/summary.json'
        summary=json.loads(summary_path.read_text()) if summary_path.exists() else {}
        live=controller_alive(root)
        report={'complete':bool(summary.get('complete')),'controller_alive':live,
                'checked_at_unix':time.time(),'trials':rows}
        (out/'progress.json').write_text(json.dumps(report,indent=2)+'\n')
        if args.once or not live:
            break
        time.sleep(30)
    copy_regular(root/'models',out/'models')
    export={'complete':bool(summary.get('complete')),'trials':rows,'task_files':summary.get('task_files'),
            'runtime_files':summary.get('runtime_files'),'budget':summary.get('budget'),
            'source_directory':str(root),'backup_directory':str(out)}
    (out/'model-summary.json').write_text(json.dumps(export,indent=2)+'\n')
    maxlen=max(map(len,secrets))
    for path in out.rglob('*'):
        if not path.is_file() or path.is_symlink():continue
        tail=b''
        with path.open('rb') as source:
            while chunk:=source.read(1024**2):
                data=tail+chunk
                if any(secret in data for secret in secrets):
                    raise SystemExit('Credential scan rejected evidence export')
                tail=data[-maxlen:]
    archive=out.parent/(out.name+'.tgz')
    with tarfile.open(archive,'w:gz') as stream:
        stream.add(out,arcname='nicer-evidence')
    with archive.open('rb') as source:digest=hashlib.file_digest(source,'sha256').hexdigest()
    receipt={'archive':str(archive),'sha256':digest,'bytes':archive.stat().st_size,
             'credential_scan_passed':True,'complete':export['complete']}
    out.with_suffix('.receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps(receipt),flush=True)


if __name__=='__main__':
    main()
