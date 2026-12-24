"""Offline diagnostics. Aggregate only after running the official per-case predicates."""
import json
import sys
from collections import Counter
from pathlib import Path
sys.path.insert(0, "/tests")
import judge as j
from guard import Cell, Wrong, package, need

GROUPS = json.loads(Path("/groups.json").read_text())["case_groups"]


def group(label):
    short = label.split("/")[0]
    family = short.split("-")[0]
    if family in ("coalesce","consent"):
        return "consent_and_duplicate_reads"
    if family in ("epochs","created","read"):
        return "mixed_revision"
    if family == "portfolio":
        return "portfolio"
    if family in ("scope","chain"):
        short = family
    name, = [k for k,v in GROUPS.items() if short in v]
    return name


def editor(code):
    helper = Path("/app/workbench.py").read_text()
    for label,m,more,_ in j.cases():
        tags = [group(label)]
        if more:
            tags.append("stale")
        step = "start"
        try:
            with Cell(code,"handle",helper) as c:
                events = m["events"]
                j.validate(c.ask(m), j.expect(m,events),len(events))
                if more:
                    step = "stale"
                    events = events + more
                    j.validate(c.ask(dict(kind="stale",events=more)), j.expect(m,events),len(events))
            yield label,tags,tags,None
        except Wrong as e:
            yield label,tags,[],step+" / "+str(e)


def finance_detail(out, audit, optimum):
    net,closing,state=audit
    passed=[]
    if type(out) is not dict:
        return passed
    safe = Counter(dict.fromkeys(closing,0))
    for ws in state:
        safe.update(j.guaranteed(ws))
    for name,expect in [("net",net),("closing",closing),("unqueried",dict(safe))]:
        try:
            j.exact(out.get(name),expect)
            passed.append(name)
        except Wrong:
            pass
    opts = {q:set(j.split(ws,q)) for ws in state for q in ws[0][0]}
    try:
        actual=out.get("options")
        need(type(actual) is dict and actual.keys()==opts.keys(),"bad keys")
        for q,sets in opts.items():
            arr=actual[q]
            need(type(arr) is list and len(arr)==len(sets),"missing")
            for g in arr:
                need(type(g) is list and all(type(i) is str for i in g),"invalid")
                k=tuple(sorted(g))
                need(k in sets,"duplicate")
                sets.remove(k)
        passed.append("options")
    except Wrong:
        pass
    paid = True
    def walk(node,state,used):
        nonlocal paid
        need(type(node) is dict,"node")
        if "pay" in node:
            j.keys(node,"pay")
            target=Counter(dict.fromkeys(closing,0))
            for ws in state:
                target.update(j.guaranteed(ws))
            try:
                j.exact(node["pay"],dict(target))
            except Wrong:
                paid = False
            return sum(target.values())
        j.keys(node,"ask branches")
        q=node["ask"]
        need(type(q) is str and q not in used and len(used)<2,"query")
        ix = next((i for i,w in enumerate(state) if q in w[0][0]),None)
        need(ix is not None,"unknown")
        groups=j.split(state[ix],q)
        branches=node["branches"]
        need(type(branches) is list and len(branches)==len(groups),"missing")
        values=[]
        for b in branches:
            j.keys(b,"then batches")
            a=b["batches"]
            need(type(a) is list and all(type(k) is str for k in a),"bad receipt")
            key=tuple(sorted(a))
            need(key in groups,"duplicate")
            child=state[:ix]+[groups.pop(key)]+state[ix+1:]
            values.append(walk(b["then"],child,used|{q}))
        return min(values)
    try:
        value=walk(out.get("plan"),state,set())
        passed.append("branches")
        if paid:
            passed.append("pay")
            if value==optimum:
                passed.append("optimal")
    except Wrong:
        pass
    return passed


def finance(code):
    tags="net closing unqueried options branches pay optimal".split()
    for i,(label,(book,_,_)) in enumerate(j.cases()):
        audit=j.books(book)
        optimum=j.upper(audit[2])
        passed=[]
        try:
            with Cell(code,"settle") as c:
                out=c.ask(j.export(book,i))
            passed=finance_detail(out,audit,optimum)
            j.grade(out,audit,optimum)
            assert passed==tags
            yield label,tags,passed,None
        except Wrong as e:
            yield label,tags,passed,str(e)


def main():
    pkg="inkbook" if Path("/app/workbench.py").exists() else "desk"
    try:
        code=package("/app/"+pkg)
    except Wrong as e:
        print(json.dumps(dict(rejected=str(e),passed=0)))
        return
    total=Counter()
    hits=Counter()
    failed={}
    count=0
    for label,tags,passed,error in (editor if pkg=="inkbook" else finance)(code):
        count+=1
        total.update(tags)
        hits.update(passed)
        if error:
            failed[label]=error
    print(json.dumps(dict(total=count,passed=count-len(failed),groups={k:[hits[k],v] for k,v in total.items()},
                          failures=failed),sort_keys=True))


if __name__=="__main__":
    main()
