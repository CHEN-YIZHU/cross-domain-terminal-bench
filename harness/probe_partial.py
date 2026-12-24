"""One overwritten target and one intact target must cause a whole-batch rejection."""
from pathlib import Path
import sys

root=Path(__file__).resolve().parents[1]
task=root/"tasks/notebook-rebase"
sys.path[:0]=[str(root/"harness"),str(task/"tests")]
from replay_turn import snapshots
from scenarios import cell,change,fix
from judge import expect,validate
from guard import Cell,Wrong

if __name__=="__main__":
    default=root/"runs/evidence/v2"
    trial,=(Path(sys.argv[1]) if len(sys.argv)>1 else default).glob("20*Z/evaluated/*__kfi37TR")
    m=dict(kind="start",base=dict(files={"x":["k"]},cells={"k":cell("xy")},views={"a":["k"]}),
           events=[change(0,1,"x")],fixes=[fix("a",5,1,"X"),fix("a",6,1,"Y")])
    assert expect(m,m["events"]) is None
    seen={}
    for meta,_,_,files in snapshots(trial):
        if meta["turn"] not in (6,):continue
        with Cell({k[:-3]:v.decode() for k,v in files.items()},"handle",(task/"environment/app/workbench.py").read_text()) as child:
            out=child.ask(m)
        try:
            validate(out,None,1);result="pass"
        except Wrong as e:result=str(e)
        print(trial.name,meta["turn"],"expected reject","actual",out["kind"],"edits",len(out.get("edits",[])),result)
        seen[meta["turn"]]=out["kind"]
    assert seen=={6:"submit"}
