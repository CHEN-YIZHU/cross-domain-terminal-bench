"""Reconstruct an as-of close and optimize a two-receipt contingency plan."""

import csv
from datetime import date, timedelta
from functools import lru_cache
from io import StringIO
from itertools import combinations


def _read(files, name):
    return csv.DictReader(StringIO(files[name + '.csv']))


class _Pool:
    """Feasible local assignments, represented by bits when conditioning."""

    def __init__(self, batches, deposits, net, merchant_index, windows):
        self.deposits = deposits
        self.merchants = sorted({merchant_index[b['merchant']] for b in batches})
        local_merchant = {m: i for i, m in enumerate(self.merchants)}
        batch_by_id = {b['id']: (i, b) for i, b in enumerate(batches)}
        self.answers = []
        choices = []
        for deposit in deposits:
            deposit_date = date.fromisoformat(deposit['date'])
            eligible = []
            for batch_id in set(deposit['eligible'].split('|')):
                if batch_id not in batch_by_id:
                    continue
                i, batch = batch_by_id[batch_id]
                start, end = windows[batch_id]
                if start <= deposit_date <= end:
                    eligible.append(batch_id)
            eligible.sort()
            candidates = []
            memo = tuple(sorted(deposit['memo'].split('|'))) if deposit['memo'] else None
            for count in (1, 2):
                for ids in combinations(eligible, count):
                    if memo is not None and ids != memo:
                        continue
                    records = [batch_by_id[b] for b in ids]
                    if len({b['merchant'] for _, b in records}) != 1:
                        continue
                    if sum(net[b] for b in ids) != int(deposit['cents']):
                        continue
                    mask = sum(1 << i for i, _ in records)
                    merchant = local_merchant[merchant_index[records[0][1]['merchant']]]
                    candidates.append((ids, mask, merchant))
            choices.append(candidates)
            self.answers.append([c[0] for c in candidates])

        # Solve the most constrained rows first; returned tuples retain row order.
        order = sorted(range(len(deposits)), key=lambda r: len(choices[r]))

        @lru_cache(None)
        def possible(depth, used):
            if depth == len(order):
                return True
            return any(not (used & mask) and possible(depth + 1, used | mask)
                       for _, mask, _ in choices[order[depth]])

        assignments = []
        assignment = [0] * len(deposits)

        def visit(depth, used):
            if depth == len(order):
                assignments.append(tuple(assignment))
                return
            row = order[depth]
            for answer, (_, mask, _) in enumerate(choices[row]):
                if not (used & mask) and possible(depth + 1, used | mask):
                    assignment[row] = answer
                    visit(depth + 1, used | mask)

        visit(0, 0)
        self.full = (1 << len(assignments)) - 1
        self.groups = [[0] * len(c) for c in choices]
        self.credits = []
        for number, assigned in enumerate(assignments):
            credit = [0] * len(self.merchants)
            for row, answer in enumerate(assigned):
                self.groups[row][answer] |= 1 << number
                credit[choices[row][answer][2]] += int(deposits[row]['cents'])
            self.credits.append(credit)
        self._stats = {}
        self._best = {}

    def branches(self, state, row):
        return [(answer, state & group)
                for answer, group in enumerate(self.groups[row]) if state & group]

    def stats(self, state):
        if state not in self._stats:
            remaining = state
            minima = None
            while remaining:
                bit = remaining & -remaining
                credit = self.credits[bit.bit_length() - 1]
                if minima is None:
                    minima = credit[:]
                else:
                    minima = [min(a, b) for a, b in zip(minima, credit)]
                remaining -= bit
            self._stats[state] = (sum(minima), minima)
        return self._stats[state]

    def best_one(self, state):
        """Guaranteed incremental payment from at most one local query."""
        if state not in self._best:
            base = self.stats(state)[0]
            best_gain, best_row = 0, None
            for row in range(len(self.deposits)):
                children = self.branches(state, row)
                if len(children) <= 1:
                    continue
                gain = min(self.stats(child)[0] for _, child in children) - base
                if gain > best_gain:
                    best_gain, best_row = gain, row
            self._best[state] = (best_gain, best_row)
        return self._best[state]


def settle(files):
    """Return exact workpapers and a minimax plan using at most two lookups."""
    cutoff = date.fromisoformat(next(_read(files, 'close'))['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in _read(files, 'holidays')}
    closing = {r['merchant']: int(r['opening']) for r in _read(files, 'merchants')}
    merchants = sorted(closing)
    merchant_index = {m: i for i, m in enumerate(merchants)}
    batches = {r['id']: r for r in _read(files, 'batches')
               if date.fromisoformat(r['date']) <= cutoff}
    net = dict.fromkeys(batches, 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for row in _read(files, name):
            if date.fromisoformat(row['received']) > cutoff:
                continue
            revision = int(row['revision'])
            previous = latest.get(row['id'])
            if previous is None or revision > previous[0]:
                latest[row['id']] = (revision, row)
    signs = {'sale': 1, 'refund': -1, 'fee': -1, 'hold': -1, 'release': 1}
    for _, row in latest.values():
        batch = row['batch']
        if (row['status'] != 'posted' or batch not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        amount = int(row['cents'])
        kind = row['kind']
        net[batch] += signs[kind] * amount
        if kind in ('hold', 'release'):
            closing[batches[batch]['merchant']] -= signs[kind] * amount

    windows = {}
    by_pool = {}
    for batch in batches.values():
        start = date.fromisoformat(batch['date'])
        end, count = start, 0
        while count < 2:
            end += timedelta(days=1)
            if end.weekday() < 5 and end not in holidays:
                count += 1
        windows[batch['id']] = (start, end)
        by_pool.setdefault(batch['pool'], [[], []])[0].append(batch)
    for row in _read(files, 'bank'):
        if date.fromisoformat(row['date']) <= cutoff:
            by_pool.setdefault(row['pool'], [[], []])[1].append(row)
    pools = [_Pool(sorted(bs, key=lambda b: b['id']),
                   sorted(ds, key=lambda d: d['id']), net, merchant_index, windows)
             for _, (bs, ds) in sorted(by_pool.items())]
    full = [pool.full for pool in pools]

    def pay(states):
        amounts = [0] * len(merchants)
        for pool, state in zip(pools, states):
            for merchant, amount in zip(pool.merchants, pool.stats(state)[1]):
                amounts[merchant] += amount
        return dict(zip(merchants, amounts))

    def one_query(states):
        best_gain, best = 0, None
        for index, (pool, state) in enumerate(zip(pools, states)):
            gain, row = pool.best_one(state)
            if gain > best_gain:
                best_gain, best = gain, (index, row)
        return best_gain, best

    # For any evidence, per-merchant minima add across independent pools,
    # even when the same merchant operates in several pools. Thus scalar
    # guaranteed totals also add, and a query changes only one local term.
    baseline = sum(pool.stats(state)[0] for pool, state in zip(pools, full))
    best_score, first = baseline, None
    for index, pool in enumerate(pools):
        base_local = pool.stats(pool.full)[0]
        for row in range(len(pool.deposits)):
            branches = pool.branches(pool.full, row)
            if len(branches) <= 1:
                continue
            scores = []
            for _, child in branches:
                states = full[:]
                states[index] = child
                gain, _ = one_query(states)
                scores.append(baseline - base_local + pool.stats(child)[0] + gain)
            score = min(scores)
            if score > best_score:
                best_score, first = score, (index, row)

    def build(states, action, remaining):
        if action is None:
            return {'pay': pay(states)}
        index, row = action
        pool = pools[index]
        branches = []
        for answer, child in pool.branches(states[index], row):
            next_states = states[:]
            next_states[index] = child
            next_action = one_query(next_states)[1] if remaining > 1 else None
            branches.append({'batches': list(pool.answers[row][answer]),
                             'then': build(next_states, next_action, remaining - 1)})
        return {'ask': pool.deposits[row]['id'], 'branches': branches}

    options = {}
    for pool in pools:
        for row, deposit in enumerate(pool.deposits):
            options[deposit['id']] = [list(pool.answers[row][answer])
                                     for answer, _ in pool.branches(pool.full, row)]
    return {'net': net, 'closing': closing, 'unqueried': pay(full),
            'options': options, 'plan': build(full, first, 2)}
