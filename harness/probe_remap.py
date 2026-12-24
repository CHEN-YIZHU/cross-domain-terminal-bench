"""Two one-cent deposits. Only the identity of the restricted batch changes."""
from collections import Counter
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root/"harness"), str(root/"tasks/settlement-desk/tests")]
from replay_turn import snapshots
from guard import Cell, Wrong
from judge import grade


def check(source, restricted):
    day = "2026-06-16"
    header = "id,batch,date,kind,cents,revision,received,status\n"
    files = {
        "close.csv": f"cutoff\n{day}\n", "holidays.csv": "date\n",
        "merchants.csv": "merchant,opening\nM,0\nN,0\n",
        "batches.csv": f"id,pool,merchant,date\nA,P,M,{day}\nB,P,N,{day}\n",
        "bank.csv": "id,pool,date,cents,eligible,memo\n"
                    f"T1,P,{day},1,A|B,\nT2,P,{day},1,{restricted},\n",
        "transactions.csv": header + f"x,A,{day},sale,1,1,{day},posted\ny,B,{day},sale,1,1,{day},posted\n",
        "reserves.csv": header, "refunds.csv": header
    }
    other = "B" if restricted == "A" else "A"
    world = ({"T1": (other,), "T2": (restricted,)}, Counter(M=1,N=1))
    with Cell(source,"settle") as child:
        grade(child.ask(files), ({"A":1,"B":1}, {"M":0,"N":0}, [[world]]), 2)


if __name__ == "__main__":
    default = root/"runs/evidence/v2"
    trial, = (Path(sys.argv[1]) if len(sys.argv)>1 else default).glob("20*Z/evaluated/*__TyyLwG8")
    observed = {}
    for meta,_,_,files in snapshots(trial):
        turn = meta["turn"]
        if turn not in (25,40):
            continue
        source = {k[:-3]:v.decode() for k,v in files.items()}
        for restricted in ("A","B"):
            try:
                check(source,restricted)
                outcome = "pass"
            except Wrong as exc:
                outcome = str(exc)
            print(trial.name,turn,"T2="+restricted,outcome)
            observed[turn,restricted] = outcome
    assert observed == {(25,"A"):"no complete response", (25,"B"):"pass",
                        (40,"A"):"pass", (40,"B"):"pass"}
