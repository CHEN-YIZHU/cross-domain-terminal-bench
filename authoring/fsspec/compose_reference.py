"""Compose independently stored repairs in an owned authoring checkout.

This records textual conflicts for review; a successful composition still needs
native and hidden tests through the ordinary candidate submission path.
"""
import argparse
import difflib
import json
import hashlib
from pathlib import Path
import subprocess
import tempfile


def git(repo, *args, check=True):
    return subprocess.run(['git','-c','core.hooksPath=/dev/null','-C',str(repo),*args],
                          capture_output=True,check=check)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo',required=True,type=Path)
    p.add_argument('--golds',required=True,type=Path)
    p.add_argument('--out',required=True,type=Path)
    p.add_argument('--compatibility',type=Path)
    a=p.parse_args();a.out.mkdir(exist_ok=False,parents=True)
    base={};current={};conflicts=[];applied=[]
    for patch in sorted(a.golds.glob('*.patch')):
        git(a.repo,'reset','--hard','baseline');git(a.repo,'clean','-fd')
        answer=git(a.repo,'apply',str(patch),check=False)
        if answer.returncode:
            raise RuntimeError('Gold does not apply to baseline: '+patch.name+' '+answer.stderr.decode()[:300])
        paths=[line.split(' b/',1)[1] for line in patch.read_text().splitlines() if line.startswith('diff --git a/')]
        for name in paths:
            target=a.repo/name
            wanted=target.read_bytes() if target.exists() else b''
            if name not in base:
                before=git(a.repo,'show','baseline:'+name,check=False)
                base[name]=before.stdout if before.returncode==0 else b''
                current[name]=base[name]
            if current[name]==base[name] or current[name]==wanted:
                current[name]=wanted;continue
            with tempfile.TemporaryDirectory() as tmp:
                fs=[Path(tmp)/x for x in ('current','base','wanted')]
                for f,b in zip(fs,(current[name],base[name],wanted)):f.write_bytes(b)
                merged=subprocess.run(['git','merge-file','-p','--diff3',*map(str,fs)],capture_output=True)
            if merged.returncode:
                dest=a.out/'conflicts'/patch.stem/name
                dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(merged.stdout)
                conflicts.append({'patch':patch.name,'path':name,'review':str(dest.relative_to(a.out))})
            else:current[name]=merged.stdout
        applied.append(patch.name)
    git(a.repo,'reset','--hard','baseline');git(a.repo,'clean','-fd')
    if a.compatibility:
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp)
            for name,raw in current.items():
                target=work/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
            answer=subprocess.run(['git','apply',str(a.compatibility.resolve())],cwd=work,capture_output=True)
            if answer.returncode:raise RuntimeError('Compatibility patch failed: '+answer.stderr.decode())
            current={name:(work/name).read_bytes() for name in current}
    diff=[]
    for name,after in sorted(current.items()):
        before=base[name]
        if before==after:continue
        target=a.out/'files'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(after)
        diff.append('diff --git a/'+name+' b/'+name+'\n')
        diff.extend(difflib.unified_diff(before.decode().splitlines(True),after.decode().splitlines(True),
                                       fromfile='a/'+name if before else '/dev/null',tofile='b/'+name if after else '/dev/null'))
    (a.out/'reference.patch').write_text(''.join(diff))
    report={'baseline':git(a.repo,'rev-parse','baseline').stdout.decode().strip(),'patches':applied,
            'files':len(current),'conflicts':conflicts,'ordinary_verifier_tested':False, 'compatibility_patch_sha256':hashlib.sha256(a.compatibility.read_bytes()).hexdigest() if a.compatibility else None}
    (a.out/'composition.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'patches':len(applied),'files':len(current),'conflicts':len(conflicts)}))


if __name__=='__main__':main()
