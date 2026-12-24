"""Targeted policy counterexamples in addition to the original audit."""
from copy import deepcopy
from pathlib import Path
import json
import sys

task = Path("tasks", sys.argv[1]).resolve()
sys.path.insert(0, str(task / "tests"))
import judge as j
from guard import Cell, Wrong, package


def refusal(label, check, *args):
    try:
        check(*args)
    except Wrong as e:
        print(json.dumps({"rejected": label, "reason": str(e)}))
    else:
        raise AssertionError(label)


def software():
    sys.path.insert(0, str(task / "environment/app"))
    import workbench as wb
    helper = (task / "environment/app/workbench.py").read_text()
    source = package(task/"solution/inkbook")
    cases = {label: m for label,m,_,_ in j.cases()}
    left, right = cases["twin-left"], cases["twin-right"]
    assert left["base"] == right["base"] and left["fixes"] == right["fixes"]
    assert wb.replay(left["base"],left["events"]) == wb.replay(right["base"],right["events"])
    with Cell(source, "handle", helper) as w:
        plan = w.ask(left)
    j.validate(plan, j.expect(left,left["events"]), 1)
    refusal("snapshot-only", j.validate, plan, j.expect(right,right["events"]), 1)
    m = cases["simultaneous-reads"]
    exp = j.expect(m, [])
    with Cell(source, "handle", helper) as w:
        base = w.ask(m)
    j.validate(base, exp, 0)
    # Equivalent physical bytes produced by rewriting a whole SQL line.
    broad = dict(file="order.md", start=[2,0], end=[2,18], text=" SELECT net, vat")
    refusal("rewrite entire SQL line", j.validate, dict(base, edits=[broad]), exp, 0)
    # Two legal replacements split into four operations.
    split = []
    for e in base["edits"]:
        row, col = e["start"]
        mid = [row,col+1]
        split += [dict(e, end=mid,text=e["text"][0]), dict(e,start=mid,text=e["text"][1:])]
    j.validate(dict(base, edits=split[::-1]), exp, 0)
    print(json.dumps({"accepted": "split two replacements into four reversed edits"}))
    m = cases["single/0/start"]
    with Cell(source, "handle", helper) as w:
        plan = w.ask(m)
    expected = j.expect(m, [])
    j.validate(plan, expected, 0)
    # Replace every identical occurrence, including the unselected twin.
    other = m["base"]["views"]["other"][0]
    physical = m["base"]["cells"][other]["body"]
    key = m["base"]["views"]["q"][-1]
    intent = next(f for f in m["fixes"] if f["view"] == "q")
    a,b = intent["write"]
    word = wb.virtual(m["base"],"q").encode()[a:b].decode()
    both = []
    for k in [key,other]:
        for offset in [physical.index(word),physical.rindex(word)]:
            file,start = wb.locate(m["base"],k,offset)
            _,end = wb.locate(m["base"],k,offset+len(word))
            both.append(dict(file=file,start=start,end=end,text=intent["text"]))
    original = [e for e in plan["edits"] if e["file"] != both[0]["file"]]
    refusal("global replace", j.validate, dict(plan,edits=original+both), expected, 0)
    refusal("boolean version", j.validate, dict(plan, version=False), expected, 0)


def finance():
    book = json.loads((task / "tests/public-book.json").read_text())
    audit = j.books(book)
    target = j.upper(audit[2])
    with Cell(package(task/"solution/desk"), "settle") as w:
        output = w.ask(j.export(book))
    j.grade(output,audit,target)

    def wrong(label,plan):
        refusal(label,j.grade,dict(output,plan=plan),audit,target)

    def pay(owners):
        return {"pay": {k:owners.get(k,0) for k in audit[1]}}

    # Greedy first-fit T1=B, T2=C1, T3=D1, T4=D2, T5=E. This assignment
    # is feasible, but is neither unique nor observable before queries.
    wrong("single favorable greedy matching",pay(dict(B=20000,C=20000,D=20000,E=5000)))
    plan = deepcopy(output["plan"])
    heads = {tuple(sorted(b["batches"])):b for b in plan["branches"]}
    assert plan["ask"] == "T1"
    # The root cannot split on T5 without consuming a query.
    x = heads[("B",)]
    assert x["then"]["ask"] == "T5"
    x["then"] = deepcopy(x["then"]["branches"][0]["then"])
    wrong("future T5 used without asking", plan)
    plan = deepcopy(output["plan"])
    branch = next(b for b in plan["branches"] if len(b["batches"])==2)
    assert branch["then"]["ask"] == "T2"
    leaf = branch["then"]["branches"][0]
    amount = leaf["then"]["pay"]
    assert sum(amount.values()) == 60000
    less = deepcopy(plan)
    target_leaf = next(b for b in less["branches"] if len(b["batches"])==2)
    target_leaf["then"]["branches"][0]["then"]["pay"]["D"] -= 1
    wrong("non-binding leaf underpaid by one cent", less)
    leaf["then"] = dict(ask="T5", branches=[
        dict(batches=[m],then=pay({**amount,m:5000})) for m in ("E","F")])
    wrong("two P queries plus one Q query", plan)
    wrong("guarantee only without payment schedule", {"pay": {"total":55000}})


if __name__ == "__main__":
    (software if task.name == "notebook-rebase" else finance)()
