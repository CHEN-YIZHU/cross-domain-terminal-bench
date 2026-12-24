"""Third accounting implementation. Compare local worlds and all optimal values.
Run from repo root. No model submissions or reference solution are imported.
"""
import json
import sys
from datetime import date
from functools import cache
from itertools import combinations, product
from math import prod
from pathlib import Path

TASK = Path("tasks/settlement-desk").resolve()
sys.path.insert(0, str(TASK / "tests"))
import judge


def rebuild(book):
    cut = date.fromisoformat(book["cutoff"])
    holidays = set(map(date.fromisoformat, book["holidays"]))
    batches = {b["id"]: b for b in book["batches"] if date.fromisoformat(b["date"]) <= cut}
    balance = dict(book["opening"])
    net = {}
    # Collapse entire identical exported rows, keeping different event IDs.
    events = {tuple(sorted(x.items())) for x in book["events"]}
    rates = {"sale": (1, 0), "fee": (-1, 0), "refund": (-1, 0),
             "hold": (-1, 1), "release": (1, -1)}
    for bid, batch in batches.items():
        cash = reserve = 0
        for row in events:
            e = dict(row)
            if e["batch"] == bid and date.fromisoformat(e["date"]) <= cut:
                a, b = rates[e["kind"]]
                cash += a * e["cents"]
                reserve += b * e["cents"]
        net[bid] = cash
        balance[batch["merchant"]] += reserve

    def eligible(key, deposit):
        start = date.fromisoformat(batches[key]["date"]).toordinal()
        end = date.fromisoformat(deposit["date"]).toordinal()
        # An arrival on d is in-window until the day AFTER the second working day.
        working = [date.fromordinal(n) for n in range(start+1, cut.toordinal()+1)]
        business = [d for d in working if d.weekday() < 5 and d not in holidays]
        last = business[1] if len(business) >= 2 else cut
        return start <= end <= last.toordinal() and key in deposit["eligible"]

    ledger = []
    for pool in sorted({b["pool"] for b in batches.values()}):
        ids = sorted(k for k in batches if batches[k]["pool"] == pool)
        # Subset masks represent whole batches already used in this pool.
        states = [(0, {})]
        for r in book["bank"]:
            if r["pool"] != pool or date.fromisoformat(r["date"]) > cut:
                continue
            possible = []
            for mask in range(1, 1 << len(ids)):
                if mask.bit_count() > 2:
                    continue
                group = tuple(k for i,k in enumerate(ids) if mask >> i & 1)
                if r["memo"] is not None and tuple(sorted(r["memo"])) != group:
                    continue
                if not all(eligible(k, r) for k in group):
                    continue
                if len({batches[k]["merchant"] for k in group}) != 1:
                    continue
                if sum(net[k] for k in group) == r["cents"]:
                    possible.append((mask, group))
            states = [(used | mask, dict(matches, **{r["id"]: group}))
                      for used,matches in states for mask,group in possible if not (used & mask)]
        worlds = []
        for used, matches in states:
            cash = {}
            for i, k in enumerate(ids):
                if used >> i & 1:
                    m = batches[k]["merchant"]
                    cash[m] = cash.get(m, 0) + net[k]
            worlds.append((matches, cash))
        assert 1 <= len(worlds) <= 96
        ledger.append(worlds)
    return net, balance, ledger


def policy_value(ledger):
    # Bitsets of feasible worlds. Solve the global game directly, without
    # materializing the Cartesian product or computing marginal gains.
    @cache
    def state(i, mask):
        choices = {}
        amounts = []
        for j, (matches, cash) in enumerate(ledger[i]):
            if mask >> j & 1:
                amounts.append(cash)
                for q, answer in matches.items():
                    split = choices.setdefault(q, {})
                    split[answer] = split.get(answer, 0) | (1 << j)
        owners = set().union(*amounts)
        safe = sum(min(x.get(m, 0) for x in amounts) for m in owners)
        return safe, [tuple(s.values()) for s in choices.values() if len(s) > 1]

    @cache
    def game(masks, left):
        best = sum(state(i, m)[0] for i, m in enumerate(masks))
        if left:
            for i, m in enumerate(masks):
                for groups in state(i, m)[1]:
                    worst = min(game(masks[:i]+(child,)+masks[i+1:], left-1) for child in groups)
                    best = max(best, worst)
        return best
    return game(tuple((1 << len(w))-1 for w in ledger), 2)


def public_table(ledger):
    joint = []
    for branch in product(*ledger):
        assignments = {q: v for match, _ in branch for q, v in match.items()}
        totals = {k: sum(c.get(k, 0) for _,c in branch)
                  for k in set().union(*(c for _,c in branch))}
        joint.append((assignments, totals))
    qs = sorted(joint[0][0])

    def split(worlds, queries):
        groups = {}
        for w in worlds:
            key = tuple(w[0][q] for q in queries)
            groups.setdefault(key, []).append(w)
        return groups

    def floor(ws):
        return sum(min(c.get(m, 0) for _,c in ws) for m in "BCDEF")

    def guarantee(ws, queries):
        return min(map(floor, split(ws, queries).values()))

    fixed = {"+".join(pair): guarantee(joint, pair) for pair in combinations(qs, 2)}
    follow = {"+".join(key[0]): {q: guarantee(ws, [q]) for q in qs[1:]}
              for key, ws in split(joint, ["T1"]).items()}
    assert len(joint) == 32 and max(fixed.values()) == 50000
    assert min(max(row.values()) for row in follow.values()) == 55000
    return dict(fixed=fixed, after_T1=follow)


def canonical(worlds):
    return sorted((sorted(proof.items()),sorted(cash.items())) for proof,cash in worlds)


def check(label, book):
    net, closing, ledger = rebuild(book)
    gn, gc, expected = judge.books(book)
    assert (gn, gc) == (net, closing), label
    assert list(map(canonical,ledger)) == list(map(canonical,expected)), label
    value = policy_value(ledger)
    assert value == judge.upper(expected), label
    data = dict(label=label, counts=list(map(len, ledger)), joint=prod(map(len,ledger)), optimum=value)
    if label == "sample":
        data.update(net=net, closing=closing, **public_table(ledger))
    print(json.dumps(data, sort_keys=True))


if __name__ == "__main__":
    check("sample", json.loads((TASK / "tests/public-book.json").read_text()))
    for label, (book, _, _) in judge.cases():
        check(label, book)
