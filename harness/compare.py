"""Recompute matched V2 summaries from raw records and diagnostic replay outputs."""
from contextlib import redirect_stdout
from io import StringIO
from math import comb, sqrt
from pathlib import Path
from statistics import median
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from verify_records import verify
from replay_turn import snapshots

DATA=Path("runs/evidence/v2")
MODELS=["gpt-6.1-sol","deepseek-v4.1-flash-1214"]
DS1017=["gpt-6.1-sol","deepseek-v4.1-flash-1017"]


def interval(k,n):
    z=1.959963985
    center=(k+z*z/2)/(n+z*z)
    radius=z*sqrt(k*(n-k)/n+z*z/4)/(n+z*z)
    return [round(max(0,center-radius),4),round(min(1,center+radius),4)]


def fisher(a,b):
    n,m=len(a),len(b)
    k=sum(a)+sum(b)
    weights=[comb(n,x)*comb(m,k-x) for x in range(n+1) if 0<=k-x<=m]
    obs=comb(n,sum(a))*comb(m,sum(b))
    return round(sum(x for x in weights if x<=obs)/sum(weights),6)


def records():
    matched=None
    for run in sorted(DATA.glob("20*Z")):
        cfg=json.loads((run/"evaluated/config.json").read_text())
        assert cfg["n_concurrent_trials"]==4 and cfg["n_samples"] in [2,5]
        phase="pilot" if cfg["n_samples"]==2 else "confirm"
        stream=StringIO()
        with redirect_stdout(stream):
            verify(run)
        for line in stream.getvalue().splitlines():
            d=json.loads(line)
            name=d["trial"]
            task=name.split("__")[0]
            trial=run/"evaluated"/name
            events=[json.loads(s) for s in (trial/"agent/observable.jsonl").read_text().splitlines()]
            start=events[0]
            assert start["version"] in ("1.3","1.4")
            if start["version"]=="1.4":
                phase="ds1017"
                assert d["model"] in DS1017
                assert start["served_model"]==d["model"]
            else:
                assert start["model"] in MODELS
            assert start["max_tokens"]==65536 and start["max_turns"]==64
            spec=(start["tools"],start["system"])
            if matched is None:
                matched=spec
            assert spec==matched
            d.update(phase=phase,task=task,stop=events[-1].get("stop"))
            if d["valid"] or d.get("error")=="AgentTimeoutError":
                if not d["valid"]:
                    assert d["score"] is None
                    d["stop"]=d["error"]
                path=DATA/"replays"/(name+".jsonl")
                results=[json.loads(s) for s in path.read_text().splitlines()]
                expected=[entry[0] for entry in snapshots(trial)]
                assert len(results)==len(expected),name
                for out,meta in zip(results,expected):
                    assert all(out[k]==v for k,v in meta.items())
                if results:
                    last=results[-1]
                    assert d["sha256"]==last["sha256"]
                    assert int(last["passed"]==last["total"])==d.get("raw_reward",d["score"])
                    successes=[x for x in results if x["passed"]==x.get("total")]
                    first=successes[0] if successes else None
                    d.update(passed=last["passed"],total=last["total"],groups=last["groups"],
                             snapshots=len(results),first_turn=first["turn"] if first else None,
                             first_seconds=first["seconds"] if first else None,
                             regression=bool(first and any(x["passed"]!=x.get("total") and
                                              x["seconds"]>first["seconds"] for x in results)))
                else:
                    assert d["score"]==0
                    unchanged=json.loads((DATA/(task+"-unchanged.json")).read_text())
                    d.update(snapshots=0,passed=unchanged["passed"],total=unchanged["total"],
                             groups=unchanged["groups"],first_turn=None,first_seconds=None,regression=False)
            yield d


def summarize(rows):
    summary={}
    for phase in ("pilot","confirm","ds1017"):
        for task in ("notebook-rebase","settlement-desk"):
            groups={}
            lists=[]
            for model in (DS1017 if phase=="ds1017" else MODELS):
                batch=[d for d in rows if (d["phase"],d["task"],d["model"])==(phase,task,model)]
                valid=sorted([d for d in batch if d["valid"]],key=lambda d:d["run"])
                if not valid:
                    continue
                scores=[int(d["score"]) for d in valid]
                lists.append(scores)
                n=len(valid)
                stats={"passed":sum(scores),"n":n,"invalid":len(batch)-n,
                       "wilson95":interval(sum(scores),n),"trials":[d["trial"] for d in valid]}
                for k in ("agent_seconds","calls","input","output","first_seconds"):
                    vals=[d[k] for d in valid if d.get(k)!=None]
                    stats[k+"_median"]=median(vals) if vals else None
                groups[model]=stats
            if groups:
                summary[phase+" "+task]={"groups":groups,"fisher_p":fisher(*lists) if len(lists)==2 else None}
    valid=[d for d in rows if d["valid"]]
    summary["total"]=dict(valid=len(valid),invalid=len(rows)-len(valid),
                          **{k:sum(d[k] for d in valid) for k in ("input","cache","output","agent_seconds","calls")})
    summary["all_attempts"]=dict(count=len(rows),**{k:sum(d[k] for d in rows)
                                  for k in ("input","cache","output","agent_seconds","calls","snapshots") if all(k in d for d in rows)})
    return summary


if __name__=="__main__":
    assert __debug__
    rows=list(records())
    assert rows
    for name,text in (("trials.jsonl","".join(json.dumps(d,sort_keys=True)+"\n" for d in rows)),
                      ("comparison.json",json.dumps(summarize(rows),indent=2,sort_keys=True)+"\n")):
        file=DATA/name
        if sys.argv[1:]==["--check"]:
            assert file.read_text()==text, name
            print("Verified",file)
        else:
            file.write_text(text)
