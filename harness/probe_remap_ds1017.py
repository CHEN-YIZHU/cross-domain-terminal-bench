"""A separate ds1017 implementation of the one-cent forced-allocation counterexample."""
from pathlib import Path
import sys
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"harness"))
from probe_remap import check,snapshots,Wrong

base=Path(sys.argv[1]) if len(sys.argv)>1 else root/"runs/evidence/v2"
trial,=base.glob("20*Z/evaluated/*__xaP7cwi")
out={}
for meta,_,_,files in snapshots(trial):
    turn=meta["turn"]
    if turn not in (18,30,35):continue
    for forced in ("A","B"):
        try:
            check({k[:-3]:v.decode() for k,v in files.items()},forced)
            reason="pass"
        except Wrong as e:reason=str(e)
        out[turn,forced]=reason
        print(trial.name,turn,"T2="+forced,reason)
assert all(out[35,k]=="pass" for k in ("A","B"))
assert any(out[30,k]!="pass" for k in ("A","B"))
