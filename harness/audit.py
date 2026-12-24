"""Trusted regression tests for both graders. Never import an agent submission."""

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

root = Path(__file__).resolve().parent.parent
kind = sys.argv[1]
task = root / "tasks" / kind
sys.path.insert(0, str(task / "tests"))
import judge as j
from guard import Cell, Wrong, decode, package

accepted = []
denied = []


def bad(label, fn, *args):
    try:
        fn(*args)
    except Wrong:
        denied.append(label)
        return
    raise AssertionError("surviving mutant: " + label)


def positive(label, condition):
    if not condition:
        raise AssertionError("false negative: " + label)
    accepted.append(label)


def child(source, msg=None):
    with Cell(source, "answer") as c:
        return c.ask({} if msg is None else msg)


def transport():
    bad("duplicate keys", decode, b'{"x":1,"x":2}')
    bad("NaN", decode, b'{"x":NaN}')
    bad("infinity", decode, b'{"x":1e999}')
    bad("crash", child, "raise RuntimeError()")
    bad("silent exit", child, "import os; os._exit(0)")
    bad("extra data", child, "def answer(x): print('1'); return 2")
    bad("output cap", child, "def answer(x): return 'x'*(4*1024**2)")
    # Probe benign resources. Never provide a hidden case or reward to this process.
    locked = child("""def answer(data):
    import socket, os
    result=[]
    for call in (lambda: open('/etc/passwd'),lambda: open('/dev/null','wb'),socket.socket,os.fork):
        try:
            handle=call()
            if handle==0: os._exit(1)
            return False
        except PermissionError:
            result.append('denied')
    return result
""")
    positive(
        "independent child denies file reads, writes, sockets and fork", locked == ["denied"] * 4
    )


def inkbook():
    data = list(j.cases())
    helper = (task / "environment/app/workbench.py").read_text()
    ref = package(task/"solution/inkbook")

    def sample(label):
        _, msg, extra, valid = next(x for x in data if x[0].startswith(label))
        with Cell(ref, "handle", helper) as worker:
            first = worker.ask(msg)
            plan = worker.ask(dict(kind="stale", events=extra)) if extra else first
        events = msg["events"] + extra
        expected = j.expect(msg, events)
        j.validate(plan, expected, len(events))
        return first, plan, expected, len(events)

    _, plan, exp, n = sample("single/0")
    bad("reject everything", j.validate, dict(kind="reject", version=n), exp, n)
    bad("partial batch", j.validate, {**plan, "edits": plan["edits"][:1]}, exp, n)
    bad("duplicate write", j.validate, {**plan, "edits": plan["edits"] * 2}, exp, n)
    broaden = deepcopy(plan)
    broaden["edits"][0]["start"][1] = 0
    bad("rewrite outside span", j.validate, broaden, exp, n)
    for label in ("right/0", "guard/0", "unselected/0", "conflict/0", "read_other/0", "mid_utf8/0"):
        _, reject, expected, v = sample(label)
        bad("ignore " + label, j.validate, {**plan, "version": v}, expected, v)
    original, retried, expect, version = sample("reflow/0/commit")
    bad("stale version", j.validate, original, expect, version)
    bad("retag stale coordinates", j.validate, {**original, "version": version}, expect, version)
    for label in ("left/0/start", "first_right/0/start", "move/0/start", "alias_gone/0"):
        _, correct, target, v = sample(label)
        bad("over-reject " + label, j.validate, dict(kind="reject", version=v), target, v)
    for name in ("consent-0", "coalesce-0-1", "created-predate", "epochs-read-1", "portfolio-8-lost"):
        _, _, expected, v = sample(name)
        bad("ignore " + name, j.validate, {**plan, "version":v}, expected, v)
    alternate = deepcopy(plan)
    alternate["edits"].reverse()
    j.validate(alternate, exp, n)
    positive("reordered independent writes", True)
    for label, msg, extra, valid in data:
        if valid and not extra and any(f["text"].startswith("net_") for f in msg["fixes"]):
            _, alt, expect, v = sample(label)
            edit = next(x for x in alt["edits"] if x["text"].startswith("net_"))
            edit.update(end=edit["start"], text="net_")
            j.validate(alt, expect, v)
            positive("insertion instead of replacement", True)
            break
    else:
        raise AssertionError("no equivalent decomposition")


def finance():
    book = json.loads((task / "tests/public-book.json").read_text())
    audit = j.books(book)
    target = j.upper(audit[2])
    positive(
        "hand ledger: 32 worlds and 55000 vs 50000",
        [len(w) for w in audit[2]] == [16, 2]
        and j.flat(audit[2]) == (55000, 50000)
        and audit[1] == {"B": 5600, "C": 6200, "D": 6800, "E": 5600, "F": 5600},
    )
    ref = package(task/"solution/desk")
    with Cell(ref, "settle") as w:
        answer = w.ask(j.export(book))
    j.grade(answer, audit, target)

    def leaves(node):
        if "pay" in node:
            yield node["pay"]
        else:
            for branch in node["branches"]:
                yield from leaves(branch["then"])

    def change(label, fn):
        altered = deepcopy(answer)
        fn(altered)
        bad(label, j.grade, altered, audit, target)

    change("incorrect before any query", lambda x: x["unqueried"].update(C=0))
    change("omit allocation", lambda x: x["options"]["T1"].pop())
    change("impossible allocation", lambda x: x["options"]["T1"].__setitem__(0, ["unknown"]))
    change("understate net", lambda x: x["net"].update(B=1))
    change("double-count reserve", lambda x: x["closing"].update(C=7400))
    change("missing reachable answer", lambda x: x["plan"]["branches"].pop())
    change(
        "duplicate branch", lambda x: x["plan"]["branches"].__setitem__(1, x["plan"]["branches"][0])
    )
    change("repeat question", lambda x: x["plan"]["branches"][0]["then"].update(ask="T1"))
    change(
        "third question",
        lambda x: x["plan"]["branches"][0]["then"]["branches"][0].update(
            then={"ask": "T2", "branches": []}
        ),
    )
    change("self-reported reward", lambda x: x.update(reward=1))
    change("all held", lambda x: x.update(plan={"pay": dict.fromkeys(audit[1], 0)}))
    def transfer(x):
        pay = next(leaves(x["plan"]))
        donor = next(k for k,v in pay.items() if v)
        recipient = next(k for k in pay if k != donor)
        pay[donor] -= 1
        pay[recipient] += 1
    change("merchant swap same total", transfer)
    change(
        "overpay non-worst leaf",
        lambda x: next(p for p in leaves(x["plan"]) if sum(p.values()) == 60000).update(D=30001),
    )
    change("boolean for cents", lambda x: next(leaves(x["plan"])).update(E=False))

    def preset(ws, qs):
        if not qs:
            amounts = Counter(dict.fromkeys(audit[1], 0))
            for group in ws:
                amounts.update(j.guaranteed(group))
            return {"pay": dict(amounts)}
        q, *rest = qs
        groups = j.split(ws[0], q)
        return dict(
            ask=q,
            branches=[
                dict(batches=list(ids), then=preset([sub, ws[1]], rest))
                for ids, sub in groups.items()
            ],
        )

    # These leaves are all safe and exact. Only the optimality check should fail.
    fixed = {**answer, "plan": preset(audit[2], ["T1", "T2"])}
    j.grade(fixed, audit, 50000)
    bad("exact safe leaves but suboptimal policy", j.grade, fixed, audit, target)
    for b in answer["plan"]["branches"]:
        b["batches"].reverse()
    answer["plan"]["branches"].reverse()
    j.grade(answer, audit, target)
    positive("normalized set and branch order", True)
    # Reverse the bank export to induce a genuinely different tie-breaking choice.
    suite = {k: v for k, v in j.cases()}
    case = suite["mixed"][0]
    a = j.books(case)
    raw = j.export(case)
    header, *rows = raw["bank.csv"].splitlines()
    order = [r["id"] for r in case["bank"]]
    rows.sort(key=lambda line: order.index(line.split(",",1)[0]))
    def ordered(items):
        return {**raw, "bank.csv":"\n".join([header, *items])+"\n"}
    with Cell(ref, "settle") as w:
        one = w.ask(ordered(rows))
    with Cell(ref, "settle") as w:
        two = w.ask(ordered(rows[::-1]))
    for test in [one, two]:
        j.grade(test, a, j.upper(a[2]))

    def second(node):
        return {tuple(sorted(x["batches"])): x["then"].get("ask") for x in node["branches"]}

    positive("different optimal follow-up", second(one["plan"]) != second(two["plan"]))
    agg = j.books(suite["uncertain-pair"][0])
    positive(
        "guaranteed merchant with no identified row", j.value(agg[2][0]) == 10 * (10001 + 4 * 87)
    )
    for tag, want in [("holiday", 2), ("weekend", 1)]:
        positive("date boundary: " + tag, len(j.books(suite[tag][0])[2][0]) == want)


if kind == "notebook-rebase":
    transport()
    inkbook()
elif kind == "settlement-desk":
    finance()
else:
    raise ValueError(kind)
print(json.dumps(dict(task=kind, positive=accepted, mutants_rejected=denied)))
