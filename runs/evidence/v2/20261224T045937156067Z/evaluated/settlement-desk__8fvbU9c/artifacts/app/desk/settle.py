"""Reconstruct an as-of ledger and optimize a two-receipt closing plan."""
import csv
from io import StringIO
from datetime import date, timedelta
from itertools import combinations


def _read(files, name):
    return list(csv.DictReader(StringIO(files[name + '.csv'])))


class _Pool:
    """Feasible local worlds, represented by bits in a Python integer."""

    def __init__(self, batches, deposits, net, deadlines):
        self.rows = deposits
        self.merchants = sorted({b['merchant'] for b in batches})
        merchant_index = {m: i for i, m in enumerate(self.merchants)}
        candidates = []
        for row in deposits:
            day = date.fromisoformat(row['date'])
            eligible = set(row['eligible'].split('|'))
            available = [i for i, b in enumerate(batches)
                         if b['id'] in eligible
                         and b['_date'] <= day <= deadlines[b['id']]]
            memo = tuple(sorted(row['memo'].split('|'))) if row['memo'] else None
            options = []
            for size in (1, 2):
                for indexes in combinations(available, size):
                    selected = [batches[i] for i in indexes]
                    ids = tuple(sorted(b['id'] for b in selected))
                    if memo is not None and ids != memo:
                        continue
                    if len({b['merchant'] for b in selected}) != 1:
                        continue
                    if sum(net[b['id']] for b in selected) != int(row['cents']):
                        continue
                    bits = sum(1 << i for i in indexes)
                    options.append((ids, bits, merchant_index[selected[0]['merchant']]))
            candidates.append(options)
        self.candidates = candidates
        order = sorted(range(len(deposits)), key=lambda i: len(candidates[i]))
        worlds = []
        totals = []
        chosen = [0] * len(deposits)
        credits = [0] * len(self.merchants)

        def visit(depth, used):
            if depth == len(order):
                worlds.append(tuple(chosen))
                totals.append(tuple(credits))
                return
            r = order[depth]
            amount = int(deposits[r]['cents'])
            for j, (_, bits, merchant) in enumerate(candidates[r]):
                if not bits & used:
                    chosen[r] = j
                    credits[merchant] += amount
                    visit(depth + 1, used | bits)
                    credits[merchant] -= amount
        visit(0, 0)
        self.full = (1 << len(worlds)) - 1
        self.totals = totals
        self.answers = []
        for r, opts in enumerate(candidates):
            groups = []
            for j, (ids, _, _) in enumerate(opts):
                mask = sum(1 << w for w, world in enumerate(worlds) if world[r] == j)
                if mask:
                    groups.append((ids, mask))
            self.answers.append(groups)
        self.safe_cache = {}
        self.best_cache = {}

    def safe(self, mask):
        if mask not in self.safe_cache:
            remaining = mask
            result = None
            while remaining:
                bit = remaining & -remaining
                values = self.totals[bit.bit_length() - 1]
                if result is None:
                    result = list(values)
                else:
                    result = [min(a, b) for a, b in zip(result, values)]
                remaining -= bit
            self.safe_cache[mask] = (sum(result), tuple(result))
        return self.safe_cache[mask]

    def branches(self, mask, row):
        return [(ids, mask & group) for ids, group in self.answers[row] if mask & group]

    def best_one(self, mask):
        """Absolute guaranteed local payment with at most one more lookup."""
        if mask not in self.best_cache:
            best, _ = self.safe(mask)
            question = None
            for r in range(len(self.rows)):
                branches = self.branches(mask, r)
                if len(branches) <= 1:
                    continue
                score = min(self.safe(sub)[0] for _, sub in branches)
                if score > best:
                    best, question = score, r
            self.best_cache[mask] = best, question
        return self.best_cache[mask]


def settle(files):
    cutoff = date.fromisoformat(_read(files, 'close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in _read(files, 'holidays')}
    closing = {r['merchant']: int(r['opening']) for r in _read(files, 'merchants')}
    batches = {}
    for row in _read(files, 'batches'):
        day = date.fromisoformat(row['date'])
        if day <= cutoff:
            row['_date'] = day
            batches[row['id']] = row
    net = dict.fromkeys(batches, 0)
    latest = {}
    for filename in ('transactions', 'refunds', 'reserves'):
        for row in _read(files, filename):
            if date.fromisoformat(row['received']) <= cutoff:
                event = row['id']
                revision = int(row['revision'])
                if event not in latest or revision > int(latest[event]['revision']):
                    latest[event] = row
    for row in latest.values():
        batch = row['batch']
        if (row['status'] != 'posted' or batch not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        kind, amount = row['kind'], int(row['cents'])
        net[batch] += amount if kind in ('sale', 'release') else -amount
        merchant = batches[batch]['merchant']
        if kind == 'hold':
            closing[merchant] += amount
        elif kind == 'release':
            closing[merchant] -= amount
    deadlines = {}
    for batch, row in batches.items():
        day, count = row['_date'], 0
        while count < 2:
            day += timedelta(days=1)
            if day.weekday() < 5 and day not in holidays:
                count += 1
        deadlines[batch] = day
    by_pool = {}
    for row in batches.values():
        by_pool.setdefault(row['pool'], [[], []])[0].append(row)
    for row in _read(files, 'bank'):
        if date.fromisoformat(row['date']) <= cutoff:
            by_pool.setdefault(row['pool'], [[], []])[1].append(row)
    pools = [_Pool(sorted(bs, key=lambda b: b['id']),
                   sorted(ds, key=lambda d: d['id']), net, deadlines)
             for _, (bs, ds) in sorted(by_pool.items())]
    states = [p.full for p in pools]

    def pay(masks):
        result = dict.fromkeys(closing, 0)
        for p, mask in zip(pools, masks):
            for merchant, amount in zip(p.merchants, p.safe(mask)[1]):
                result[merchant] += amount
        return result

    def ask_node(masks, pool_index, row_index, continuation):
        p = pools[pool_index]
        branches = []
        for ids, sub in p.branches(masks[pool_index], row_index):
            after = list(masks)
            after[pool_index] = sub
            branches.append({'batches': list(ids), 'then': continuation(after)})
        return {'ask': p.rows[row_index]['id'], 'branches': branches}

    def last_question(masks):
        best_gain, choice = 0, None
        for i, (p, mask) in enumerate(zip(pools, masks)):
            score, row = p.best_one(mask)
            gain = score - p.safe(mask)[0]
            if gain > best_gain:
                best_gain, choice = gain, (i, row)
        if choice is None:
            return {'pay': pay(masks)}
        return ask_node(masks, *choice, lambda after: {'pay': pay(after)})

    baseline = sum(p.safe(p.full)[0] for p in pools)
    gains = [p.best_one(p.full)[0] - p.safe(p.full)[0] for p in pools]
    best, choice = baseline, None
    for i, p in enumerate(pools):
        other_gain = max((g for j, g in enumerate(gains) if j != i), default=0)
        old = p.safe(p.full)[0]
        for r in range(len(p.rows)):
            branches = p.branches(p.full, r)
            if len(branches) <= 1:
                continue
            worst = min(baseline - old + p.safe(sub)[0]
                        + max(other_gain, p.best_one(sub)[0] - p.safe(sub)[0])
                        for _, sub in branches)
            if worst > best:
                best, choice = worst, (i, r)
    plan = ({'pay': pay(states)} if choice is None
            else ask_node(states, *choice, last_question))
    options = {row['id']: [list(ids) for ids, _ in p.answers[r]]
               for p in pools for r, row in enumerate(p.rows)}
    return {'net': net, 'closing': closing, 'unqueried': pay(states),
            'options': options, 'plan': plan}
