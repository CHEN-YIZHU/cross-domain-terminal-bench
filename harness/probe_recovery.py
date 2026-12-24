"""Counterfactuals on archived pilot snapshots. Uses the isolated child, never imports submissions."""
from pathlib import Path
import sys
import json
root = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"harness"))
from replay_turn import snapshots
import subprocess
if len(sys.argv)==1:
    for name in ("kz5gfPW","bHhBre8","vjqhZsB","5gJcSc5"):
        subprocess.run([sys.executable,"-ISB",__file__,name],check=True)
    raise SystemExit
trial, = (root/"runs/evidence/v2").glob("20*Z/evaluated/*__"+sys.argv[1])
task = root/"tasks"/trial.name.split("__")[0]
sys.path.insert(0,str(task/"tests"))
import judge as j
from guard import Cell, Wrong, package


def empty_pool(code):
    # One batch worth one cent, no included deposit, no queries necessary.
    files = {"close.csv":"cutoff\n2026-06-16\n", "holidays.csv":"date\n",
             "merchants.csv":"merchant,opening\nM,0\n",
             "batches.csv":"id,pool,merchant,date\nB,P,M,2026-06-16\n",
             "bank.csv":"id,pool,date,cents,eligible,memo\n"}
    header="id,batch,date,kind,cents,revision,received,status\n"
    files["transactions.csv"]=header+"sale,B,2026-06-16,sale,1,1,2026-06-16,posted\n"
    files["reserves.csv"]=files["refunds.csv"]=header
    with Cell(code,"settle") as child:
        out=child.ask(files)
    assert out==dict(net={"B":1},closing={"M":0},unqueried={"M":0},options={},plan=dict(pay={"M":0}))
    return True


def edit(code):
    from scenarios import cell,fix,change
    base=dict(files={"x":["k"]}, cells={"k":cell("xy")}, views={"a":["k"]})
    m=dict(kind="start",base=base,events=[change(1,1,"")],fixes=[fix("a",5,2,"z")])
    helper=(task/"environment/app/workbench.py").read_text()
    with Cell(code,"handle",helper) as worker:
        ans=worker.ask(m)
    j.validate(ans,j.expect(m,m["events"]),1)
    return True


def probe(code,turn,expected):
    try:
        ok=(edit if task.name=="notebook-rebase" else empty_pool)(code)
        reason="ok"
    except Wrong as exc:
        ok=False
        reason=str(exc)
    print(trial.name,turn,reason)
    assert ok==expected

versions={"kz5gfPW":{3:False,5:True},"bHhBre8":{12:False,18:False,46:True},
          "vjqhZsB":{45:True,47:False,48:False,50:True}}
if sys.argv[1]=="5gJcSc5":
    # Unmodified result. The two namesakes require changing the second only.
    from scenarios import cell,fix
    code=package(trial/"artifacts/app/inkbook")
    assert code==package(task/"environment/app/inkbook")
    base=dict(files={"x":["k"]},cells={"k":cell("x,x")},views={"a":["k"]})
    msg=dict(kind="start",base=base,events=[],fixes=[fix("a",7,1,"z")])
    with Cell(code,"handle",(task/"environment/app/workbench.py").read_text()) as worker:
        out=worker.ask(msg)
    try:
        j.validate(out,j.expect(msg,[]),0)
    except Wrong as e:
        print(trial.name,"unchanged",str(e))
    else:
        raise AssertionError("unexpected correct legacy fix")
else:
    targets=versions[sys.argv[1]]
    for meta,_,_,files in snapshots(trial):
        if meta["turn"] in targets:
            probe({k[:-3]:v.decode() for k,v in files.items()},meta["turn"],targets.pop(meta["turn"]))
    assert not targets
