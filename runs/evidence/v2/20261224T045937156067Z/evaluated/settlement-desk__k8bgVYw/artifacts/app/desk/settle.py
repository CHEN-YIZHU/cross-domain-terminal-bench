"""Reconstruct an as-of ledger and optimize an adaptive two-receipt close."""
import csv
from io import StringIO
from datetime import date, timedelta
from itertools import combinations


def settle(files):
    def read(name):
        return list(csv.DictReader(StringIO(files[name + '.csv'])))

    cutoff = date.fromisoformat(read('close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in read('holidays')}
    closing = {r['merchant']: int(r['opening']) for r in read('merchants')}
    batches = {r['id']: r for r in read('batches')
               if date.fromisoformat(r['date']) <= cutoff}
    net = dict.fromkeys(batches, 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for row in read(name):
            if date.fromisoformat(row['received']) <= cutoff:
                old = latest.get(row['id'])
                if old is None or int(row['revision']) > int(old['revision']):
                    latest[row['id']] = row
    for row in latest.values():
        bid = row['batch']
        if (row['status'] != 'posted' or bid not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        amount = int(row['cents'])
        kind = row['kind']
        net[bid] += amount if kind in ('sale', 'release') else -amount
        merchant = batches[bid]['merchant']
        if kind == 'hold':
            closing[merchant] += amount
        elif kind == 'release':
            closing[merchant] -= amount

    windows = {}
    pool_batches = {}
    for bid, row in batches.items():
        start = date.fromisoformat(row['date'])
        end = start
        remaining = 2
        while remaining:
            end += timedelta(days=1)
            if end.weekday() < 5 and end not in holidays:
                remaining -= 1
        windows[bid] = (start, end)
        pool_batches.setdefault(row['pool'], []).append(bid)
    bank_pools = {}
    for row in read('bank'):
        if date.fromisoformat(row['date']) <= cutoff:
            bank_pools.setdefault(row['pool'], []).append(row)

    pools = []
    options = {}
    for pool, rows in sorted(bank_pools.items()):
        bids = sorted(pool_batches.get(pool, []))
        bit = {bid: 1 << i for i, bid in enumerate(bids)}
        rows.sort(key=lambda r: r['id'])
        candidates = []
        for row in rows:
            day = date.fromisoformat(row['date'])
            eligible = set(row['eligible'].split('|'))
            eligible = [bid for bid in bids if bid in eligible
                        and windows[bid][0] <= day <= windows[bid][1]]
            memo = tuple(sorted(row['memo'].split('|'))) if row['memo'] else None
            choices = []
            for size in (1, 2):
                for answer in combinations(eligible, size):
                    if memo is not None and answer != memo:
                        continue
                    if len({batches[b]['merchant'] for b in answer}) != 1:
                        continue
                    if sum(net[b] for b in answer) != int(row['cents']):
                        continue
                    choices.append((answer, sum(bit[b] for b in answer),
                                    batches[answer[0]]['merchant']))
            candidates.append(choices)
        # Explore the most constrained rows first; preserve row order in answers.
        order = sorted(range(len(rows)), key=lambda i: len(candidates[i]))
        assignments = []
        answer_path = [None] * len(rows)
        credits = dict.fromkeys(sorted({batches[b]['merchant'] for b in bids}), 0)

        def enumerate_assignments(depth, used):
            if depth == len(order):
                assignments.append((tuple(answer_path), tuple(credits.values())))
                return
            i = order[depth]
            cents = int(rows[i]['cents'])
            for answer, mask, merchant in candidates[i]:
                if not used & mask:
                    answer_path[i] = answer
                    credits[merchant] += cents
                    enumerate_assignments(depth + 1, used | mask)
                    credits[merchant] -= cents

        enumerate_assignments(0, 0)
        p = _Pool(rows, tuple(credits), assignments)
        pools.append(p)
        for i, row in enumerate(rows):
            options[row['id']] = [list(a) for a in p.answers[i]]

    initial = [p.full for p in pools]

    def payment(states):
        pay = dict.fromkeys(closing, 0)
        for p, mask in zip(pools, states):
            minima, _ = p.summary(mask)
            for merchant, amount in zip(p.merchants, minima):
                pay[merchant] += amount
        return pay

    baseline = sum(p.summary(p.full)[1] for p in pools)
    best_initial = [p.best_one(p.full) for p in pools]
    # With one answer observed, only that pool changes. The second question
    # either improves that pool or takes the best unchanged-pool improvement.
    best_score = baseline
    first = None
    for pi, p in enumerate(pools):
        local_score = p.summary(p.full)[1]
        other_gain = max((score - pools[j].summary(pools[j].full)[1]
                          for j, (score, _) in enumerate(best_initial) if j != pi),
                         default=0)
        for ri in range(len(p.rows)):
            outcomes = p.partition(p.full, ri)
            if len(outcomes) <= 1:
                continue
            worst = min(baseline - local_score + max(
                p.best_one(mask)[0], p.summary(mask)[1] + other_gain)
                        for _, mask in outcomes)
            if worst > best_score:
                best_score = worst
                first = (pi, ri)

    def last_question(states):
        gain = 0
        choice = None
        for pi, (p, mask) in enumerate(zip(pools, states)):
            score, ri = p.best_one(mask)
            improvement = score - p.summary(mask)[1]
            if improvement > gain:
                gain = improvement
                choice = (pi, ri)
        if choice is None:
            return {'pay': payment(states)}
        return question(states, choice, False)

    def question(states, choice, another):
        pi, ri = choice
        p = pools[pi]
        branches = []
        for answer, mask in p.partition(states[pi], ri):
            child = list(states)
            child[pi] = mask
            then = last_question(child) if another else {'pay': payment(child)}
            branches.append({'batches': list(answer), 'then': then})
        return {'ask': p.rows[ri]['id'], 'branches': branches}

    plan = question(initial, first, True) if first else {'pay': payment(initial)}
    return {'net': net, 'closing': closing, 'unqueried': payment(initial),
            'options': options, 'plan': plan}


class _Pool:
    """A small local assignment space, represented by subset bit masks."""

    def __init__(self, rows, merchants, assignments):
        self.rows = rows
        self.merchants = merchants
        self.totals = [a[1] for a in assignments]
        self.full = (1 << len(assignments)) - 1
        self.answers = []
        for i in range(len(rows)):
            groups = {}
            for ai, (answers, _) in enumerate(assignments):
                answer = answers[i]
                groups[answer] = groups.get(answer, 0) | (1 << ai)
            self.answers.append(groups)
        self.summaries = {}
        self.best = {}

    def partition(self, mask, row):
        return [(answer, mask & group) for answer, group in self.answers[row].items()
                if mask & group]

    def summary(self, mask):
        if mask not in self.summaries:
            rest = mask
            minima = None
            while rest:
                low = rest & -rest
                totals = self.totals[low.bit_length() - 1]
                if minima is None:
                    minima = list(totals)
                else:
                    minima = [min(a, b) for a, b in zip(minima, totals)]
                rest -= low
            result = (tuple(minima), sum(minima))
            self.summaries[mask] = result
        return self.summaries[mask]

    def best_one(self, mask):
        if mask not in self.best:
            score, choice = self.summary(mask)[1], None
            for ri in range(len(self.rows)):
                outcomes = self.partition(mask, ri)
                if len(outcomes) <= 1:
                    continue
                worst = min(self.summary(child)[1] for _, child in outcomes)
                if worst > score:
                    score, choice = worst, ri
            self.best[mask] = (score, choice)
        return self.best[mask]
