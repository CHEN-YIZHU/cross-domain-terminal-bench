"""Additional, unscored composition tests. Never used for selecting official cases."""
import sys
from pathlib import Path
import json
sys.path.insert(0,"/tests")
sys.path.insert(1,"/app")
import judge as j
from guard import Cell, Wrong, package


def software():
    from scenarios import cell,fix,change
    from workbench import virtual
    for i in range(12):
        # New label lengths change physical and virtual layouts independently.
        key="原価🙂"+str(100+i)
        body="SELECT 旧税, 旧税 FROM 明細"
        public=dict(files={"report.md":[key,"u"]},cells={key:cell(body),"u":cell("USE T")},
                    views={"alpha":[key],"beta":["u",key]})
        def make(st,v,r):
            text=virtual(st,v).encode()
            at=text.rindex("旧税".encode())
            end=text.rindex("明細".encode())
            return fix(v,at,6,"税後",r,[[end,end+6]])
        events=[dict(change(0,0,"/*é🙂*/ "*i+"\n"),cell=key)]
        from workbench import replay
        current=replay(public,events)
        x,y=make(public,"alpha",0),make(current,"beta",1)
        more=[dict(op="style",lead="New totals",pad=i,eol="\r\n",cell=key)]
        if i%2:
            start=body.index("明細")
            more.append(dict(op="splice",cell=key,start=[1,start],end=[1,start+2],text="明細"))
        m=dict(kind="start",base=public,events=events,fixes=[y,x])
        assert (j.expect(m,events+more) is None)==bool(i%2)
        yield str(i),m,more


def finance():
    from books import build, CHAIN, R, CLEAR, P, WINDOW, AGG
    for i in range(12):
        case,net,closing=build([(CHAIN,1300+i),(R,408+i),(P,3010+i),
                                 ([CLEAR,WINDOW,AGG][i%3],1255)],seed=13097+i,linked=True)
        # A new order and fresh IDs, including two distinct digit strings.
        aliases = {r["id"]:str(k).zfill(4) for k,r in enumerate(case["batches"])}
        for row in case["batches"]:
            row["id"]=aliases[row["id"]]
        for row in case["events"]:
            row["batch"]=aliases[row["batch"]]
        for row in case["bank"]:
            for name in ("eligible","memo"):
                if row[name]:
                    row[name]=[aliases[x] for x in row[name]]
        audit=j.books(case)
        assert audit[:2]==({aliases[k]:v for k,v in net.items()},closing)
        yield str(i),j.export(case,i+901),audit


s=Path("/app/workbench.py").exists()
src=package("/app/inkbook" if s else "/app/desk")
fail={}
n=0
for key,inp,aux in (software if s else finance)():
    n+=1
    try:
        if s:
            with Cell(src,"handle",Path("/app/workbench.py").read_text()) as worker:
                events=inp["events"]
                j.validate(worker.ask(inp),j.expect(inp,events),len(events))
                events=events+aux
                j.validate(worker.ask(dict(kind="stale",events=aux)),j.expect(inp,events),len(events))
        else:
            with Cell(src,"settle") as worker:
                j.grade(worker.ask(inp),aux,j.upper(aux[2]))
    except Wrong as e:
        fail[key]=str(e)
print(json.dumps(dict(passed=n-len(fail),total=n,failures=fail)))
