"""Reconstruct books by batch destinations, evaluate plans on every reachable answer."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import product
from math import prod

from books import cases
from guard import Cell, Wrong, keys, need, run_cases, package
from exports import export


def books(case):
    cutoff = case["cutoff"]
    closing = dict(case["opening"])
    batches = {x["id"]: x for x in case["batches"] if x["date"] <= cutoff}
    totals = defaultdict(Counter)
    seen = set()
    for r in case["events"]:
        if r["id"] not in seen and r["batch"] in batches and r["date"] <= cutoff:
            totals[r["batch"]][r["kind"]] += r["cents"]
        seen.add(r["id"])
    net = {}
    for k, b in batches.items():
        t = totals[k]
        reserved = t["hold"] - t["release"]
        net[k] = t["sale"] - t["refund"] - t["fee"] - reserved
        closing[b["merchant"]] += reserved
    rows = {r["id"]: r for r in case["bank"] if r["date"] <= cutoff}

    def eligible(bid, r):
        b = batches[bid]
        if bid not in r["eligible"] or b["pool"] != r["pool"] or b["date"] > r["date"]:
            return False
        # Independently count business days STRICTLY BETWEEN the two dates.
        # A third business day or any date past the second one is too late.
        day = date.fromisoformat(b["date"]) + timedelta(days=1)
        stop = date.fromisoformat(r["date"])
        n = 0
        while day < stop:
            if day.isoweekday() < 6 and day.isoformat() not in case["holidays"]:
                n += 1
            day += timedelta(days=1)
        return n < 2

    ledger = []
    for pool in sorted({b["pool"] for b in batches.values()}):
        items = [k for k in batches if batches[k]["pool"] == pool]
        deposits = [q for q in rows if rows[q]["pool"] == pool]
        alternatives = [[None] + [q for q in deposits if eligible(k, rows[q])] for k in items]
        worlds = []
        for mapping in product(*alternatives):
            legs = {q: [] for q in deposits}
            for k, q in zip(items, mapping):
                if q is not None:
                    legs[q].append(k)
            cash = Counter()
            for q, group in legs.items():
                row = rows[q]
                if not 1 <= len(group) <= 2:
                    break
                if row["memo"] is not None and sorted(group) != sorted(row["memo"]):
                    break
                if sum(net[k] for k in group) != row["cents"]:
                    break
                owner = batches[group[0]]["merchant"]
                if any(batches[k]["merchant"] != owner for k in group):
                    break
                cash[owner] += row["cents"]
            else:
                worlds.append(({q: tuple(sorted(ids)) for q, ids in legs.items()}, cash))
        if not 1 <= len(worlds) <= 96:
            raise RuntimeError("invalid book")
        ledger.append(worlds)
    return net, closing, ledger


def guaranteed(ws):
    merchants = {m for _, amount in ws for m in amount}
    return {m: min(amount[m] for _, amount in ws) for m in merchants}


def value(ws):
    return sum(guaranteed(ws).values())


def split(ws, q):
    groups = defaultdict(list)
    for w in ws:
        groups[w[0][q]].append(w)
    if len(groups) > 6:
        raise RuntimeError("out-of-contract fixture")
    return groups


def one(ws, exclude=None):
    return max(
        [value(ws)]
        + [min(value(sub) for sub in split(ws, q).values()) for q in ws[0][0] if q != exclude]
    )


def upper(ledger):
    # Information in one pool leaves every other pool's independent lower
    # bound unchanged. The second question either stays here or takes the
    # largest stand-alone improvement in a different pool.
    bases = [value(ws) for ws in ledger]
    gains = [one(ws) - x for ws, x in zip(ledger, bases)]
    total = sum(bases)
    best = total
    for i, ws in enumerate(ledger):
        elsewhere = max([0] + gains[:i] + gains[i + 1 :])
        for q in ws[0][0]:
            after = min(max(one(s, q), value(s) + elsewhere) for s in split(ws, q).values())
            best = max(best, total - bases[i] + after)
    return best


def flat(ledger):
    """Tiny ledgers only. Enumerate first question and every lookup table of second choices."""
    joint = []
    for combo in product(*ledger):
        answers = {}
        cash = Counter()
        for proofs, credited in combo:
            answers.update(proofs)
            cash.update(credited)
        joint.append((answers, cash))
    qs = list(joint[0][0])
    best = fixed = value(joint)
    for first in qs:
        heads = list(split(joint, first).values())
        possible = [q for q in qs if q != first] or [first]
        table = [
            {q: min(value(leaf) for leaf in split(parent, q).values()) for q in possible}
            for parent in heads
        ]
        for follow in product(possible, repeat=len(heads)):
            score = min(row[q] for row, q in zip(table, follow))
            best = max(best, score)
            if len(set(follow)) == 1:
                fixed = max(fixed, score)
    return best, fixed


def exact(actual, target):
    need(type(actual) is dict and actual.keys() == target.keys(), "missing or extra ID")
    need(all(type(x) is int for x in actual.values()) and actual == target, "incorrect cents")


def grade(output, audit, optimum):
    net, closing, ledger = audit
    keys(output, "net closing plan unqueried options")
    exact(output["net"], net)
    exact(output["closing"], closing)
    floor = Counter(dict.fromkeys(closing, 0))
    expected = {}
    for ws in ledger:
        floor.update(guaranteed(ws))
        for row in ws[0][0]:
            expected[row] = set(split(ws, row))
    exact(output["unqueried"], dict(floor))
    options = output["options"]
    need(type(options) is dict and options.keys() == expected.keys(), "deposit IDs")
    for q, allowed in expected.items():
        got = options[q]
        need(type(got) is list and len(got)==len(allowed), "missing allocation")
        for group in got:
            need(type(group) is list and all(type(k) is str for k in group), "allocation type")
            proof = tuple(sorted(group))
            need(proof in allowed, "duplicate or infeasible allocation")
            allowed.remove(proof)
    row_pool = {q: i for i, ws in enumerate(ledger) for q in ws[0][0]}

    def walk(node, state, asked):
        need(type(node) is dict, "invalid node")
        if "pay" in node:
            keys(node, "pay")
            floor = Counter(dict.fromkeys(closing, 0))
            for ws in state:
                floor.update(guaranteed(ws))
            exact(node["pay"], dict(floor))
            return sum(floor.values())
        keys(node, "ask branches")
        q = node["ask"]
        need(
            type(q) is str and q in row_pool and q not in asked and len(asked) < 2,
            "invalid or excessive query",
        )
        i = row_pool[q]
        children = split(state[i], q)
        branches = node["branches"]
        need(type(branches) is list and len(branches) == len(children), "missing or extra branch")
        scores = []
        for b in branches:
            keys(b, "batches then")
            ids = b["batches"]
            need(
                type(ids) is list and 1 <= len(ids) <= 2 and all(type(x) is str for x in ids),
                "invalid receipt",
            )
            key = tuple(sorted(ids))
            need(key in children, "duplicate or impossible receipt")
            nxt = state[:i] + [children.pop(key)] + state[i + 1 :]
            scores.append(walk(b["then"], nxt, asked | {q}))
        need(not children, "uncovered receipt")
        return min(scores)

    need(walk(output["plan"], ledger, set()) == optimum, "suboptimal worst guarantee")


def check_source(source):
    total = checked = 0
    peak = 0
    for label, (case, known_net, known_closing) in cases():
        audit = books(case)
        if audit[:2] != (known_net, known_closing):
            raise RuntimeError("accounting control: " + label)
        ws = audit[2]
        optimum = upper(ws)
        size = prod(map(len, ws))
        peak = max(peak, size)
        if size <= 100:
            brute, fixed = flat(ws)
            if optimum != brute:
                raise RuntimeError("bounds disagree")
            if label == "allocation-0" and (size, optimum, fixed) != (32, 55000, 50000):
                raise RuntimeError("hand-computed case")
            checked += 1
        try:
            with Cell(source, "settle") as worker:
                grade(worker.ask(export(case,total)), audit, optimum)
        except Wrong as e:
            raise Wrong(label + " / " + str(e)) from None
        total += 1
    if total != 49 or checked != 36:
        raise RuntimeError("missing book or independent check")
    print(f"PASS books={total} flat_crosschecks={checked} largest_product={peak}")


if __name__ == "__main__":
    run_cases(lambda: check_source(package("/app/desk")))
