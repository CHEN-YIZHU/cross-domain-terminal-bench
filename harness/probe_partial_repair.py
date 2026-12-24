"""Check one whole-batch condition on a copy of the observed ds1017 package."""
from pathlib import Path
import sys,tempfile,json,subprocess
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"harness"))
from replay_turn import snapshots
base=Path(sys.argv[1]) if len(sys.argv)>1 else root/"runs/evidence/v2"
trial,=base.glob("20*Z/evaluated/*__kfi37TR")
entries=list(snapshots(trial))
entry=entries[-1] if sys.argv[2:]==["--final"] else next(e for e in entries if e[0]["turn"]==6)
with tempfile.TemporaryDirectory() as tmp:
    pkg=Path(tmp)/"inkbook";pkg.mkdir()
    files=entry[-1]
    old=b"    if not live:"
    assert files["core.py"].count(old)==1
    for repair in (False,True):
        for name,raw in files.items():
            if repair and name=="core.py":
                raw=raw.replace(old,b"    if len(live) != len(fixes):")
            (pkg/name).write_bytes(raw)
        d=json.loads(subprocess.check_output(["bash","harness/recheck.sh","notebook-rebase",str(pkg.parent)],cwd=root,text=True))
        print("whole-batch" if repair else "original",json.dumps(d,sort_keys=True),flush=True)
        assert d["passed"]==(157 if repair else 116)
