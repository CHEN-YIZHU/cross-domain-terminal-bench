"""Trace the sign of holds and releases independently of the payment planner."""
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root/"harness"), str(root/"tasks/settlement-desk/tests")]
from replay_turn import snapshots
from guard import Cell


def check(source, kind):
    day = "2026-06-16"
    header = "id,batch,date,kind,cents,revision,received,status\n"
    files = {
        "close.csv": f"cutoff\n{day}\n", "holidays.csv": "date\n",
        "merchants.csv": "merchant,opening\nM,1\n",
        "batches.csv": f"id,pool,merchant,date\nA,P,M,{day}\n",
        "bank.csv": "id,pool,date,cents,eligible,memo\n",
        "transactions.csv": header + f"x,A,{day},sale,2,1,{day},posted\n",
        "reserves.csv": header + f"y,A,{day},{kind},1,1,{day},posted\n",
        "refunds.csv": header
    }
    with Cell(source,"settle") as child:
        out = child.ask(files)
    assert out["unqueried"] == {"M":0} and out["plan"] == {"pay":{"M":0}}
    return out["net"]["A"],out["closing"]["M"]


if __name__ == "__main__":
    assert __debug__
    default = root/"runs/evidence/v2"
    trial, = (Path(sys.argv[1]) if len(sys.argv)>1 else default).glob("20*Z/evaluated/*__o5Bfq8G")
    expected = {"hold":(1,2), "release":(3,0)}
    seen = []
    for meta,_,_,files in snapshots(trial):
        turn = meta["turn"]
        if turn not in (37,46,52,63):
            continue
        seen.append(turn)
        source = {k[:-3]:v.decode() for k,v in files.items()}
        for kind,pair in expected.items():
            net,balance = check(source,kind)
            print(trial.name, turn, kind, "net", net, "closing", balance, "expected", *pair)
            assert net == pair[0]
            assert balance == (2-pair[1] if turn in (46,52) else pair[1])
    assert seen == [37,46,52,63]
