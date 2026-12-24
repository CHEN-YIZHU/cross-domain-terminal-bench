"""Three independent ambiguous receipts worth 2, 3 and 5 cents, two global questions."""
from pathlib import Path
from collections import Counter
import sys

root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/"harness"),str(root/"tasks/settlement-desk/tests")]
from replay_turn import snapshots
from guard import Cell,Wrong
from judge import grade,upper

def fixture():
    day="2026-06-16"
    header="id,batch,date,kind,cents,revision,received,status\n"
    files={"close.csv":f"cutoff\n{day}\n","holidays.csv":"date\n",
           "merchants.csv":"merchant,opening\n","batches.csv":"id,pool,merchant,date\n",
           "bank.csv":"id,pool,date,cents,eligible,memo\n","transactions.csv":header,
           "reserves.csv":header,"refunds.csv":header}
    net,closing,ledger={},{},[]
    for i,cents in enumerate((2,3,5)):
        ids=[]
        for j in (0,1):
            k=f"B{i}{j}";merchant=f"M{i}{j}";ids.append(k)
            closing[merchant]=0;net[k]=cents
            files["merchants.csv"]+=f"{merchant},0\n"
            files["batches.csv"]+=f"{k},P{i},{merchant},{day}\n"
            files["transactions.csv"]+=f"E{i}{j},{k},{day},sale,{cents},1,{day},posted\n"
        q=f"T{i}"
        files["bank.csv"]+=f"{q},P{i},{day},{cents},{'|'.join(ids)},\n"
        ledger.append([({q:(k,)},Counter({f"M{i}{j}":cents})) for j,k in enumerate(ids)])
    return files,(net,closing,ledger)

def worst(node):
    if "pay" in node:return sum(node["pay"].values())
    return min(worst(b["then"]) for b in node["branches"])

if __name__=="__main__":
    default=root/"runs/evidence/v2"
    trial,=(Path(sys.argv[1]) if len(sys.argv)>1 else default).glob("20*Z/evaluated/*__bVc6hx7")
    files,audit=fixture()
    assert upper(audit[2])==8
    seen={}
    for meta,_,_,fs in snapshots(trial):
        if meta["turn"] not in (16,18,19):continue
        with Cell({k[:-3]:v.decode() for k,v in fs.items()},"settle") as child:
            out=child.ask(files)
        try:
            grade(out,audit,8);reason="pass"
        except Wrong as exc:reason=str(exc)
        seen[meta["turn"]]=worst(out["plan"])
        print(trial.name,meta["turn"],"first",out["plan"].get("ask"),"worst",seen[meta["turn"]],"optimum",8,reason)
    assert seen=={16:8,18:7,19:8}
