"""Replay public, model-generated fuzz input using the packages before and after a rollback."""
from ast import literal_eval
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT/"tasks/notebook-rebase"
sys.path[:0] = [str(ROOT/"harness"), str(TASK/"tests")]
from replay_turn import snapshots
from guard import Cell, Wrong
from judge import expect, validate


def main():
    default = ROOT/"runs/evidence/v2"
    trial, = (Path(sys.argv[1]) if len(sys.argv)>1 else default).glob("20*Z/evaluated/*__Py8rG8Q")
    log = trial/"agent/observable.jsonl"
    entries = map(json.loads,log.read_text().splitlines())
    event, = (e for e in entries if e["event"]=="terminal" and e["turn"]==44)
    header,*lines = event["result"]["stdout"].splitlines()
    assert "MISMATCH trial 3158" in header
    print(header)
    m = {"kind":"start"}
    for field,line in zip(("base","events","fixes"),lines):
        assert line.startswith(field+" ") and len(line)<4096
        m[field] = literal_eval(line.split(" ",1)[1])
    target = expect(m,m["events"])
    assert target is not None
    helper = (TASK/"environment/app/workbench.py").read_text()
    seen = {}
    for meta,_,_,files in snapshots(trial):
        turn = meta["turn"]
        if turn not in (39,43,45,52):
            continue
        with Cell({k[:-3]:v.decode() for k,v in files.items()},"handle",helper) as worker:
            answer = worker.ask(m)
        try:
            validate(answer,target,len(m["events"]))
            ok = True
        except Wrong:
            ok = False
        print(trial.name,turn,"expected submit","actual", answer["kind"],"valid",ok)
        seen[turn] = ok
    assert seen == {39:False,43:True,45:False,52:False}


if __name__ == "__main__":
    assert __debug__
    main()
