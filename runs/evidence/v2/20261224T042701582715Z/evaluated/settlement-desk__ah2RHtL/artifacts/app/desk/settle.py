"""Reconstruct an as-of ledger and optimize an adaptive receipt plan."""
import csv
import io
from datetime import date, timedelta
from functools import lru_cache
from itertools import combinations


def settle(files):
    def rows(name):
        return list(csv.DictReader(io.StringIO(files[name])))

    cutoff = date.fromisoformat(rows('close.csv')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in rows('holidays.csv')}
    closing = {r['merchant']: int(r['opening']) for r in rows('merchants.csv')}
    merchants = sorted(closing)
    merchant_index = {m: i for i, m in enumerate(merchants)}
    batches = {}
    deadlines = {}
    for r in rows('batches.csv'):
        day = date.fromisoformat(r['date'])
        if day > cutoff:
            continue
        batches[r['id']] = (r['pool'], r['merchant'], day)
        end = day
        remaining = 2
        while remaining:
            end += timedelta(days=1)
            if end.weekday() < 5 and end not in holidays:
                remaining -= 1
        deadlines[r['id']] = end
    net = {b: 0 for b in sorted(batches)}
    latest = {}
    for filename in ('transactions.csv', 'refunds.csv', 'reserves.csv'):
        for r in rows(filename):
            if date.fromisoformat(r['received']) > cutoff:
                continue
            revision = int(r['revision'])
            old = latest.get(r['id'])
            if old is None or revision > old[0]:
                latest[r['id']] = (revision, r)
    signs = {'sale': 1, 'refund': -1, 'fee': -1, 'hold': -1, 'release': 1}
    for _, r in latest.values():
        b = r['batch']
        if r['status'] != 'posted' or b not in batches:
            continue
        if date.fromisoformat(r['date']) > cutoff:
            continue
        amount = int(r['cents'])
        kind = r['kind']
        net[b] += signs[kind] * amount
        if kind in ('hold', 'release'):
            closing[batches[b][1]] += amount if kind == 'hold' else -amount

    by_pool = {}
    for b, (pool, _, _) in batches.items():
        by_pool.setdefault(pool, [])
    for r in rows('bank.csv'):
        day = date.fromisoformat(r['date'])
        if day <= cutoff:
            by_pool.setdefault(r['pool'], []).append((r, day))

    pools = []
    options = {}
    for pool, deposits in sorted(by_pool.items()):
        deposits.sort(key=lambda pair: pair[0]['id'])
        pool_batches = sorted(b for b in batches if batches[b][0] == pool)
        bit = {b: 1 << i for i, b in enumerate(pool_batches)}
        candidates = []
        for r, day in deposits:
            eligible = sorted({b for b in r['eligible'].split('|')
                               if b in bit and batches[b][2] <= day <= deadlines[b]})
            if r['memo']:
                sets = [tuple(sorted(r['memo'].split('|')))]
            else:
                sets = [(b,) for b in eligible] + list(combinations(eligible, 2))
            eligible_set = set(eligible)
            valid = []
            for answer in sets:
                if len(answer) not in (1, 2) or len(set(answer)) != len(answer):
                    continue
                if not set(answer) <= eligible_set:
                    continue
                if len({batches[b][1] for b in answer}) != 1:
                    continue
                if sum(net[b] for b in answer) != int(r['cents']):
                    continue
                mask = sum(bit[b] for b in answer)
                owner = merchant_index[batches[answer[0]][1]]
                valid.append((answer, mask, owner))
            candidates.append(valid)

        order = sorted(range(len(deposits)), key=lambda j: len(candidates[j]))
        assignments = []
        chosen = [None] * len(deposits)
        credits = [0] * len(merchants)

        def enumerate_assignments(depth, used):
            if depth == len(order):
                assignments.append((tuple(chosen), tuple(credits)))
                return
            j = order[depth]
            amount = int(deposits[j][0]['cents'])
            for answer, mask, owner in candidates[j]:
                if used & mask:
                    continue
                chosen[j] = answer
                credits[owner] += amount
                enumerate_assignments(depth + 1, used | mask)
                credits[owner] -= amount

        enumerate_assignments(0, 0)
        pools.append(_Pool(deposits, assignments, len(merchants)))
        for j, (r, _) in enumerate(deposits):
            options[r['id']] = [list(a) for a in sorted(pools[-1].answers[j])]

    initial = tuple(p.full for p in pools)

    def total_score(states):
        return sum(p.summary(s)[1] for p, s in zip(pools, states))

    @lru_cache(None)
    def optimize(states, budget):
        base = total_score(states)
        best = base
        action = None
        if budget == 0:
            return best, action
        if budget == 1:
            for i, (p, s) in enumerate(zip(pools, states)):
                gain, j = p.one_query(s)
                if base + gain > best:
                    best, action = base + gain, (i, j)
            return best, action
        for i, (p, s) in enumerate(zip(pools, states)):
            for j in range(len(p.deposits)):
                groups = p.partition(s, j)
                if len(groups) <= 1:
                    continue
                worst = None
                for _, child in groups:
                    next_states = states[:i] + (child,) + states[i + 1:]
                    value = optimize(next_states, budget - 1)[0]
                    worst = value if worst is None else min(worst, value)
                    if worst <= best:
                        break
                if worst > best:
                    best, action = worst, (i, j)
        return best, action

    def payments(states):
        amounts = [0] * len(merchants)
        for p, s in zip(pools, states):
            for i, value in enumerate(p.summary(s)[0]):
                amounts[i] += value
        return dict(zip(merchants, amounts))

    def plan(states, budget):
        _, action = optimize(states, budget)
        if action is None:
            return {'pay': payments(states)}
        i, j = action
        p = pools[i]
        branches = []
        for answer, child in p.partition(states[i], j):
            next_states = states[:i] + (child,) + states[i + 1:]
            branches.append({'batches': list(answer), 'then': plan(next_states, budget - 1)})
        return {'ask': p.deposits[j][0]['id'], 'branches': branches}

    return {'net': net, 'closing': closing, 'unqueried': payments(initial),
            'options': options, 'plan': plan(initial, 2)}


class _Pool:
    """Bitsets of feasible local assignments keep all conditioning local."""

    def __init__(self, deposits, assignments, merchant_count):
        self.deposits = deposits
        self.assignments = assignments
        self.merchant_count = merchant_count
        self.full = (1 << len(assignments)) - 1
        self.answers = [{} for _ in deposits]
        for index, (answers, _) in enumerate(assignments):
            for j, answer in enumerate(answers):
                self.answers[j][answer] = self.answers[j].get(answer, 0) | (1 << index)
        self.summary_cache = {}
        self.one_cache = {}

    def partition(self, state, j):
        return [(a, state & mask) for a, mask in sorted(self.answers[j].items())
                if state & mask]

    def summary(self, state):
        if state not in self.summary_cache:
            remaining = state
            minima = None
            while remaining:
                bit = remaining & -remaining
                amounts = self.assignments[bit.bit_length() - 1][1]
                if minima is None:
                    minima = list(amounts)
                else:
                    minima = [min(a, b) for a, b in zip(minima, amounts)]
                remaining ^= bit
            self.summary_cache[state] = (tuple(minima), sum(minima))
        return self.summary_cache[state]

    def one_query(self, state):
        if state not in self.one_cache:
            base = self.summary(state)[1]
            best, row = 0, None
            for j in range(len(self.deposits)):
                groups = self.partition(state, j)
                gain = min(self.summary(child)[1] for _, child in groups) - base
                if gain > best:
                    best, row = gain, j
            self.one_cache[state] = (best, row)
        return self.one_cache[state]
