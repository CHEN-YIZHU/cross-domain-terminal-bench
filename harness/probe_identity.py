"""Distinguish no operation, new identity and transient insertion on the same two letters.

A separate diagnostic only. It never changes the submitted package or the score.
"""
from pathlib import Path
import sys
import json

ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT/"tasks/notebook-rebase"
sys.path[:0] = [str(ROOT/"harness"), str(TASK/"tests")]
from replay_turn import snapshots
from guard import Cell, Wrong, package
from judge import expect, validate
from scenarios import cell, change, fix

HELPER = (TASK/"environment/app/workbench.py").read_text()
TESTS = {
    "empty": ([change(1,1,"")], "submit"),
    "same": ([change(1,2,"y")], "reject"),
    "undo": ([change(1,1,"q"),change(1,2,"")], "reject"),
}


def check(code):
    results = {}
    for name,(events,target) in TESTS.items():
        base = dict(files={"x":["k"]},cells={"k":cell("xy")},views={"a":["k"]})
        msg = dict(kind="start",base=base,events=events,fixes=[fix("a",5,2,"z")])
        expected = expect(msg, events)
        assert (expected is None) == (target == "reject")
        response = None
        try:
            with Cell(code,"handle",HELPER) as child:
                response = child.ask(msg)
            validate(response,expected,len(events))
            results[name] = "pass"
        except Wrong as exc:
            kind = response.get("kind") if type(response) is dict else None
            results[name] = kind if kind in ("submit","reject") and kind != target else str(exc)
    return results


if __name__ == "__main__":
    assert __debug__
    print(json.dumps({"oracle": check(package(TASK/"solution/inkbook"))}))
    paths = sys.argv[1:] or sorted((ROOT/"runs/evidence/v2").glob("20*Z/evaluated/notebook-rebase__*"))
    for path in paths:
        trial = Path(path)
        last = {}
        for meta,_,_,files in snapshots(trial):
            current = check({k[:-3]:v.decode() for k,v in files.items()})
            if current != last:
                print(json.dumps(dict(trial=trial.name,turn=meta["turn"],**current)))
                last = current
        if (trial/"artifacts/app/inkbook").is_dir():
            final = check(package(trial/"artifacts/app/inkbook"))
            assert not last or last == final
            print(json.dumps(dict(trial=trial.name,turn="final",**final)))
