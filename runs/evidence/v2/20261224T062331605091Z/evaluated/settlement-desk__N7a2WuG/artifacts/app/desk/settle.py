"""Reconstruct an as-of ledger and optimize a two-receipt closing plan."""
import csv
from io import StringIO
from datetime import date, timedelta
from functools import lru_cache
from itertools import combinations


class _Pool:
    """Feasible local worlds; subsets are represented by integer bit masks."""

    def __init__(self, batches, deposits, net, merchant_index, windows):
        self.deposits = deposits
        candidates = []
        for row in deposits:
            eligible = set(filter(None, row['eligible'].split('|')))
            day = date.fromisoformat(row['date'])
            valid = [b for b in batches if b['id'] in eligible
                     and windows[b['id']][0] <= day <= windows[b['id']][1]]
            memo = frozenset(row['memo'].split('|')) if row['memo'] else None
            choices = []
            for size in (1, 2):
                for group in combinations(valid, size):
                    ids = tuple(sorted(b['id'] for b in group))
                    if memo is not None and frozenset(ids) != memo:
                        continue
                    if len({b['merchant'] for b in group}) != 1:
                        continue
                    if sum(net[b['id']] for b in group) != int(row['cents']):
                        continue
                    mask = sum(1 << batches.index(b) for b in group)
                    choices.append((ids, mask, merchant_index[group[0]['merchant']]))
            candidates.append(choices)

        self.worlds = []
        self.credits = []
        order = sorted(range(len(deposits)), key=lambda i: len(candidates[i]))
        answers = [None] * len(deposits)
        credit = [0] * len(merchant_index)

        def visit(level, used):
            if level == len(order):
                self.worlds.append(tuple(answers))
                self.credits.append(tuple(credit))
                return
            d = order[level]
            amount = int(deposits[d]['cents'])
            for ids, mask, merchant in candidates[d]:
                if used & mask:
                    continue
                answers[d] = ids
                credit[merchant] += amount
                visit(level + 1, used | mask)
                credit[merchant] -= amount

        visit(0, 0)
        self.full = (1 << len(self.worlds)) - 1
        self.answer_masks = []
        for d in range(len(deposits)):
            groups = {}
            for i, world in enumerate(self.worlds):
                answer = world[d]
                groups[answer] = groups.get(answer, 0) | (1 << i)
            self.answer_masks.append(dict(sorted(groups.items())))

    @lru_cache(None)
    def pay(self, state):
        remaining = state
        lowest = None
        while remaining:
            bit = remaining & -remaining
            values = self.credits[bit.bit_length() - 1]
            if lowest is None:
                lowest = list(values)
            else:
                lowest = [min(a, b) for a, b in zip(lowest, values)]
            remaining -= bit
        return tuple(lowest)

    def branches(self, state, deposit):
        return [(answer, state & mask)
                for answer, mask in self.answer_masks[deposit].items()
                if state & mask]

    @lru_cache(None)
    def best_one(self, state):
        base = sum(self.pay(state))
        best_gain, best_deposit = 0, None
        for d in range(len(self.deposits)):
            parts = self.branches(state, d)
            if len(parts) <= 1:
                continue
            gain = min(sum(self.pay(child)) for _, child in parts) - base
            if gain > best_gain:
                best_gain, best_deposit = gain, d
        return best_gain, best_deposit


def settle(files):
    """Return JSON workpapers and a worst-case optimal adaptive receipt plan."""
    def rows(name):
        return list(csv.DictReader(StringIO(files[name + '.csv'])))

    cutoff = date.fromisoformat(rows('close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in rows('holidays')}
    closing = {r['merchant']: int(r['opening']) for r in rows('merchants')}
    merchants = sorted(closing)
    merchant_index = {m: i for i, m in enumerate(merchants)}
    batches = {r['id']: r for r in rows('batches')
               if date.fromisoformat(r['date']) <= cutoff}
    net = dict.fromkeys(sorted(batches), 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for row in rows(name):
            if date.fromisoformat(row['received']) > cutoff:
                continue
            previous = latest.get(row['id'])
            if previous is None or int(row['revision']) > int(previous['revision']):
                latest[row['id']] = row
    for row in latest.values():
        if (row['status'] != 'posted' or row['batch'] not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        b = row['batch']
        amount = int(row['cents'])
        kind = row['kind']
        net[b] += amount if kind in ('sale', 'release') else -amount
        if kind in ('hold', 'release'):
            closing[batches[b]['merchant']] += amount if kind == 'hold' else -amount

    windows = {}
    for b, row in batches.items():
        start = end = date.fromisoformat(row['date'])
        business_days = 0
        while business_days < 2:
            end += timedelta(days=1)
            if end.weekday() < 5 and end not in holidays:
                business_days += 1
        windows[b] = (start, end)
    bank_by_pool = {}
    for row in rows('bank'):
        if date.fromisoformat(row['date']) <= cutoff:
            bank_by_pool.setdefault(row['pool'], []).append(row)
    pools = []
    for pool_id in sorted(bank_by_pool):
        local_batches = sorted((b for b in batches.values() if b['pool'] == pool_id),
                               key=lambda b: b['id'])
        deposits = sorted(bank_by_pool[pool_id], key=lambda r: r['id'])
        pools.append(_Pool(local_batches, deposits, net, merchant_index, windows))

    options = {}
    for pool in pools:
        for d, row in enumerate(pool.deposits):
            options[row['id']] = [list(a) for a in pool.answer_masks[d]]
    states = tuple(p.full for p in pools)

    def payment(current):
        values = [0] * len(merchants)
        for pool, state in zip(pools, current):
            values = [a + b for a, b in zip(values, pool.pay(state))]
        return dict(zip(merchants, values))

    initial_pay = payment(states)
    base = sum(initial_pay.values())
    gains = [p.best_one(s)[0] for p, s in zip(pools, states)]
    best_value, first = base, None
    for i, pool in enumerate(pools):
        outside = max((g for j, g in enumerate(gains) if j != i), default=0)
        old_score = sum(pool.pay(states[i]))
        for d in range(len(pool.deposits)):
            parts = pool.branches(states[i], d)
            if len(parts) <= 1:
                continue
            value = base + min(sum(pool.pay(child)) - old_score
                               + max(outside, pool.best_one(child)[0])
                               for _, child in parts)
            if value > best_value:
                best_value, first = value, (i, d)

    def ask(i, d, current, continuation):
        pool = pools[i]
        branches = []
        for answer, child in pool.branches(current[i], d):
            updated = list(current)
            updated[i] = child
            branches.append({'batches': list(answer),
                             'then': continuation(tuple(updated))})
        return {'ask': pool.deposits[d]['id'], 'branches': branches}

    def final_question(current):
        best_gain, choice = 0, None
        for i, (pool, state) in enumerate(zip(pools, current)):
            gain, d = pool.best_one(state)
            if gain > best_gain:
                best_gain, choice = gain, (i, d)
        if choice is None:
            return {'pay': payment(current)}
        return ask(*choice, current, lambda s: {'pay': payment(s)})

    plan = ({'pay': initial_pay} if first is None
            else ask(*first, states, final_question))
    # Caches belong to this invocation, including when the driver reuses a process.
    _Pool.pay.cache_clear()
    _Pool.best_one.cache_clear()
    return {'net': net, 'closing': closing, 'unqueried': initial_pay,
            'options': options, 'plan': plan}
