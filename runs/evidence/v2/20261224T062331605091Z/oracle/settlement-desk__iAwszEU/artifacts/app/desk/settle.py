"""Workpaper builder and two-step maximin policy, keeping pools independent."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from functools import lru_cache
from itertools import combinations


def prepare(book):
    cut = book["cutoff"]
    batches = {r["id"]: r for r in book["batches"] if r["date"] <= cut}
    net = dict.fromkeys(batches, 0)
    closing = book["opening"].copy()
    for x in {x["id"]: x for x in book["events"]}.values():
        if x["batch"] not in batches or x["date"] > cut:
            continue
        k, v, b = x["kind"], x["cents"], x["batch"]
        net[b] += v if k in ("sale", "release") else -v
        if k in ("hold", "release"):
            closing[batches[b]["merchant"]] += v if k == "hold" else -v
    end = {}
    for b, info in batches.items():
        d = date.fromisoformat(info["date"])
        left = 2
        while left:
            d += timedelta(days=1)
            if d.weekday() < 5 and d.isoformat() not in book["holidays"]:
                left -= 1
        end[b] = d.isoformat()
    choices = defaultdict(dict)
    for r in book["bank"]:
        if r["date"] > cut:
            continue
        group = r["pool"]
        active = sorted(
            b
            for b in set(r["eligible"])
            if b in batches
            and batches[b]["pool"] == group
            and batches[b]["date"] <= r["date"] <= end[b]
        )
        fits = []
        for n in (1, 2):
            for bundle in combinations(active, n):
                if r["memo"] is not None and sorted(r["memo"]) != list(bundle):
                    continue
                if (
                    len({batches[b]["merchant"] for b in bundle}) == 1
                    and sum(net[b] for b in bundle) == r["cents"]
                ):
                    fits.append(bundle)
        choices[group][r["id"]] = fits
    return net, closing, batches, choices


from .ingest import restore


def settle(files):
    case = restore(files)
    net, closing, info, pools = prepare(case)
    worlds = []
    for rows in pools.values():
        results = []
        order = sorted(rows, key=lambda r: len(rows[r]))

        def visit(used, match, rows=rows, results=results, order=order):
            if len(match) == len(rows):
                by_owner = Counter()
                for b in used:
                    by_owner[info[b]["merchant"]] += net[b]
                results.append((match, by_owner))
                return
            row = order[len(match)]
            for opt in rows[row]:
                if used.isdisjoint(opt):
                    visit(used.union(opt), {**match, row: opt})

        visit(set(), {})
        worlds.append(results)

    @lru_cache(None)
    def local(i, ids):
        ws = [worlds[i][k] for k in ids]
        guaranteed = ws[0][1].copy()
        for _, counts in ws[1:]:
            guaranteed &= counts
        questions = []
        for row in ws[0][0]:
            splits = defaultdict(list)
            for j, (assign, _) in zip(ids, ws):
                splits[assign[row]].append(j)
            if len(splits) > 1:
                questions.append((row, [(v, tuple(s)) for v, s in splits.items()]))
        return guaranteed, questions

    @lru_cache(None)
    def choose(state, budget):
        lower = dict.fromkeys(closing, 0)
        for i, ids in enumerate(state):
            for merchant, amount in local(i, ids)[0].items():
                lower[merchant] += amount
        best = sum(lower.values())
        node = {"pay": lower}
        if budget:
            for i, ids in enumerate(state):
                for row, answers in local(i, ids)[1]:
                    worst, branches = None, []
                    for outcome, subset in answers:
                        value, child = choose(state[:i] + (subset,) + state[i + 1 :], budget - 1)
                        worst = value if worst is None else min(worst, value)
                        branches.append({"batches": list(outcome), "then": child})
                    if worst > best:
                        best, node = worst, {"ask": row, "branches": branches}
        return best, node

    root = tuple(tuple(range(len(ws))) for ws in worlds)
    _, plan = choose(root, 2)
    options = {}
    for ws in worlds:
        for q in ws[0][0]:
            options[q] = [list(x) for x in sorted({w[0][q] for w in ws})]
    return dict(net=net, closing=closing, plan=plan, options=options,
                unqueried=choose(root, 0)[1]["pay"])
