"""Check pre-commit identity, all physical writes and observable query projections."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collections import defaultdict
from copy import deepcopy

from guard import Cell, Wrong, keys, need, run_cases, package
from scenarios import cases


def scalar(body, pos):
    line, col = pos
    lines = body.split("\n")
    i = sum(len(row) + 1 for row in lines[:line])
    for ch in lines[line]:
        if not col:
            break
        i += 1
        col -= 2 if ord(ch) > 65535 else 1
    assert col == 0
    return i


def physical(st):
    # Independent forward layout. Each row includes its exact line ending.
    rows, locations = {}, {}
    for name, ids in st["files"].items():
        out = []
        for k in ids:
            c = st["cells"][k]
            nl = c["eol"]
            out.extend([c["lead"] + nl, "```sql #" + k + nl])
            locations[k] = (name, len(out))
            out.extend(" " * c["pad"] + s + nl for s in c["body"].split("\n"))
            out.append("```" + nl)
        rows[name] = out
    return rows, locations


def origins(st, view, span):
    # Enumerate each old character's virtual UTF-8 start, no reverse slicing.
    first, last = span
    if first < 0 or first >= last:
        return
    off = 0
    for key in st["views"][view]:
        off += len(("-- " + key + "\n").encode())
        body = st["cells"][key]["body"]
        table = {off: 0}
        for i, ch in enumerate(body):
            off += len(ch.encode())
            table[off] = i + 1
        if first in table and last in table:
            a, b = table[first], table[last]
            if "\n" not in body[a:b]:
                return key, tuple(range(a, b))
            return
        off += 1


def expect(msg, events):
    st = deepcopy(msg["base"])
    live = {k: list(range(len(c["body"]))) for k, c in st["cells"].items()}
    protected = []
    intent = []
    serial = 0
    for tick in range(len(events)+1):
        for f in msg["fixes"]:
            if f.get("revision", 0) != tick:
                continue
            for j, span in enumerate([f["write"], *f["reads"]]):
                origin = origins(st, f["view"], span)
                if origin is None:
                    return
                key, indices = origin
                ids = tuple(live[key][i] for i in indices)
                protected.append((f["view"], key, ids))
                if not j:
                    intent.append((f["view"], key, ids, f["text"]))
        if tick == len(events):
            break
        e = events[tick]
        k = e.get("cell")
        typ = e["op"]
        if typ == "splice":
            c = st["cells"][k]
            old = c["body"]
            a, b = scalar(old, e["start"]), scalar(old, e["end"])
            live[k][a:b] = range(serial-len(e["text"]), serial)
            serial -= len(e["text"])
            c["body"] = old[:a] + e["text"] + old[b:]
        if typ == "style":
            st["cells"][k].update({x: e[x] for x in ("pad", "lead", "eol")})
        if typ in ("move", "drop"):
            for ids in st["files"].values():
                if k in ids:
                    ids.remove(k)
            if typ == "drop":
                del st["cells"][k]
                for ids in st["views"].values():
                    if k in ids:
                        ids.remove(k)
            else:
                st["files"][e["file"]].insert(e["index"], k)
        if typ == "view":
            st["views"][e["view"]] = list(e["cells"])
        for view, cell, ids in protected:
            if cell not in st["views"].get(view, []) or ids[0] not in live[cell]:
                return
            begin = live[cell].index(ids[0])
            if tuple(live[cell][begin : begin + len(ids)]) != ids:
                return
    desired = defaultdict(set)
    for view, k, ids, value in intent:
        a = live[k].index(ids[0])
        desired[view, k].add((a, a + len(ids), value))
    before, loc = physical(st)
    goal = deepcopy(st)
    allowed = defaultdict(list)
    for k, info in st["cells"].items():
        each = {frozenset(desired[v, k]) for v, ids in st["views"].items() if k in ids}
        if len(each) > 1:
            return
        if not each:
            continue
        body = info["body"]
        right = len(body)
        for a, b, value in sorted(each.pop(), reverse=True):
            if b > right:
                return
            y = body.count("\n", 0, a)
            x = a - body.rfind("\n", 0, a) - 1 + info["pad"]
            name, line = loc[k]
            allowed[name, line + y].append((x, x + (b - a)))
            new = goal["cells"][k]
            new["body"] = new["body"][:a] + value + new["body"][b:]
            right = a
    return before, physical(goal)[0], allowed, goal


def column(row, n):
    need(type(n) is int and 0 <= n <= len(row) * 2, "bad UTF16 column")
    for i, c in enumerate(row):
        if n == 0:
            return i
        n -= 1 + int(ord(c) > 65535)
    need(n == 0, "split UTF16 character")
    return len(row)


def validate(plan, expected, version):
    need(
        type(plan) is dict and type(plan.get("version")) is int and plan["version"] == version,
        "stale version or response type",
    )
    if expected is None:
        keys(plan, "version kind")
        need(plan["kind"] == "reject", "unsafe request accepted")
        return
    keys(plan, "version kind edits")
    need(
        plan["kind"] == "submit" and type(plan["edits"]) is list and 0 < len(plan["edits"]) <= 500,
        "valid batch not submitted",
    )
    before, goal, allowed, model = expected
    edits = defaultdict(list)
    for e in plan["edits"]:
        keys(e, "file start end text")
        f = e["file"]
        need(type(f) is str and f in before, "file")
        for attr in ("start", "end"):
            p = e[attr]
            need(type(p) is list and len(p) == 2 and all(type(n) is int for n in p), "position")
        y, a = e["start"]
        z, b = e["end"]
        value = e["text"]
        need(y == z and 0 <= y < len(before[f]) and a <= b, "range")
        need(type(value) is str and "\n" not in value and "\r" not in value, "text")
        row = before[f][y].rstrip("\r\n")
        i, j = column(row, a), column(row, b)
        need(any(l <= i <= j <= r for l, r in allowed.get((f, y), [])), "outside authorized span")
        edits[f, y].append((i, j, value))
    actual = deepcopy(before)
    for (f, y), ops in edits.items():
        right = len(before[f][y]) + 1
        for i, j, text in sorted(ops, reverse=True):
            need(j <= right and i < right, "duplicate or overlapping write")
            row = actual[f][y]
            actual[f][y] = row[:i] + text + row[j:]
            right = i
    need(actual == goal, "physical document mismatch")
    # Read the applied cells back from raw rows and compare all query bodies.
    _, starts = physical(model)
    for ids in model["views"].values():
        for k in ids:
            c = model["cells"][k]
            file, a = starts[k]
            rows = actual[file][a : a + 1 + c["body"].count("\n")]
            seen = "\n".join(r[c["pad"] :].removesuffix(c["eol"]) for r in rows)
            need(seen == c["body"], "projection changed")


def check_source(source, helper):
    ok = reject = stale = 0
    for label, msg, more, valid in cases():
        events = msg["events"]
        exp = expect(msg, events)
        final = expect(msg, events + more) if more else exp
        if (final is not None) != valid or (more and exp is None):
            raise RuntimeError("fixture invariant: " + label)
        try:
            with Cell(source, "handle", helper) as worker:
                validate(worker.ask(msg), exp, len(events))
                if more:
                    # Simulated compare-and-swap failed. No edits were committed.
                    stale += 1
                    validate(
                        worker.ask(dict(kind="stale", events=more)), final, len(events) + len(more)
                    )
            ok += valid
            reject += not valid
        except Wrong as e:
            raise Wrong(label + " / " + str(e)) from None
    if (ok, reject, stale) != (71, 86, 64):
        raise RuntimeError("empty test family")
    print(f"PASS total={ok + reject} apply={ok} reject={reject} stale={stale}")


def main():
    check_source(package("/app/inkbook"), Path("/app/workbench.py").read_text())


if __name__ == "__main__":
    run_cases(main)
