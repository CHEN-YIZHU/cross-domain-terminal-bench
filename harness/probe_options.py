"""Same one-cent fixtures as the index probe, independent submission."""
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"harness"))
from probe_remap import check, snapshots, Wrong

if __name__ == "__main__":
    assert __debug__
    default = root/"runs/evidence/v2"
    trial, = (Path(sys.argv[1]) if len(sys.argv)>1 else default).glob("20*Z/evaluated/*__TKwctXv")
    observed = {}
    for meta,_,_,files in snapshots(trial):
        turn = meta["turn"]
        if turn not in (19,22):
            continue
        for forced in ("A","B"):
            try:
                check({k[:-3]:v.decode() for k,v in files.items()},forced)
                outcome = "pass"
            except Wrong as exc:
                outcome = str(exc)
            print(trial.name,turn,"T2="+forced,outcome)
            observed[turn,forced] = outcome
    assert observed == {(turn,k):("missing allocation" if turn==19 else "pass")
                        for turn in (19,22) for k in ("A","B")}
