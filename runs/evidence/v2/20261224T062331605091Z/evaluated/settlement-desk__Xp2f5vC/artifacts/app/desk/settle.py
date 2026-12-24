"""As-of ledger reconstruction and exact, adaptive settlement planning."""
import csv
from datetime import date, timedelta
from io import StringIO
from itertools import combinations


def _rows(files, name):
    return csv.DictReader(StringIO(files[name + '.csv']))


class _Pool:
    """Feasible local worlds, represented by bits when conditioning evidence."""

    def __init__(self, batches, deposits, net, deadlines):
        self.deposits = sorted(deposits, key=lambda row: row['id'])
        self.merchants = sorted({row['merchant'] for row in batches.values()})
        merchant_index = {m: i for i, m in enumerate(self.merchants)}
        candidates = []
        batch_bits = {b: 1 << i for i, b in enumerate(sorted(batches))}
        for row in self.deposits:
            day = date.fromisoformat(row['date'])
            eligible = sorted(b for b in set(row['eligible'].split('|'))
                              if b in batches
                              and batches[b]['day'] <= day <= deadlines[b])
            memo = tuple(sorted(row['memo'].split('|'))) if row['memo'] else None
            choices = []
            for size in (1, 2):
                for group in combinations(eligible, size):
                    if memo is not None and group != memo:
                        continue
                    merchant = batches[group[0]]['merchant']
                    if any(batches[b]['merchant'] != merchant for b in group):
                        continue
                    if sum(net[b] for b in group) != int(row['cents']):
                        continue
                    choices.append((group, sum(batch_bits[b] for b in group),
                                    merchant_index[merchant]))
            candidates.append(choices)

        self.worlds = []
        self.credits = []
        order = sorted(range(len(candidates)), key=lambda i: len(candidates[i]))
        selected = [0] * len(candidates)
        credits = [0] * len(self.merchants)

        def enumerate_worlds(depth, used):
            if depth == len(order):
                self.worlds.append(tuple(selected))
                self.credits.append(tuple(credits))
                return
            i = order[depth]
            amount = int(self.deposits[i]['cents'])
            for j, (_, bits, merchant) in enumerate(candidates[i]):
                if not bits & used:
                    selected[i] = j
                    credits[merchant] += amount
                    enumerate_worlds(depth + 1, used | bits)
                    credits[merchant] -= amount

        enumerate_worlds(0, 0)
        self.full = (1 << len(self.worlds)) - 1
        self.answers = []
        for i, choices in enumerate(candidates):
            answers = []
            for j, (group, _, _) in enumerate(choices):
                mask = sum(1 << k for k, world in enumerate(self.worlds) if world[i] == j)
                if mask:
                    answers.append((group, mask))
            self.answers.append(answers)
        self.summary_cache = {}
        self.best_cache = {}

    def summary(self, state):
        if state not in self.summary_cache:
            rest = state
            minimum = None
            while rest:
                bit = rest & -rest
                values = self.credits[bit.bit_length() - 1]
                if minimum is None:
                    minimum = list(values)
                else:
                    minimum = [min(a, b) for a, b in zip(minimum, values)]
                rest ^= bit
            self.summary_cache[state] = (sum(minimum), minimum)
        return self.summary_cache[state]

    def partitions(self, state, question):
        return [(group, state & mask) for group, mask in self.answers[question]
                if state & mask]

    def best_one(self, state):
        """Best guaranteed gain from one receipt in this conditional pool."""
        if state not in self.best_cache:
            baseline = self.summary(state)[0]
            best = (0, None)
            for q in range(len(self.deposits)):
                parts = self.partitions(state, q)
                if len(parts) <= 1:
                    continue
                gain = min(self.summary(s)[0] for _, s in parts) - baseline
                if gain > best[0]:
                    best = (gain, q)
            self.best_cache[state] = best
        return self.best_cache[state]


def settle(files):
    cutoff = date.fromisoformat(next(_rows(files, 'close'))['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in _rows(files, 'holidays')}
    closing = {r['merchant']: int(r['opening']) for r in _rows(files, 'merchants')}
    batches = {}
    by_pool = {}
    deadlines = {}
    for row in _rows(files, 'batches'):
        day = date.fromisoformat(row['date'])
        if day > cutoff:
            continue
        row['day'] = day
        batches[row['id']] = row
        by_pool.setdefault(row['pool'], {})[row['id']] = row
        end = day
        count = 0
        while count < 2:
            end += timedelta(days=1)
            if end.weekday() < 5 and end not in holidays:
                count += 1
        deadlines[row['id']] = end

    net = dict.fromkeys(batches, 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for row in _rows(files, name):
            if date.fromisoformat(row['received']) > cutoff:
                continue
            old = latest.get(row['id'])
            if old is None or int(row['revision']) > int(old['revision']):
                latest[row['id']] = row
    for row in latest.values():
        if (row['status'] != 'posted' or row['batch'] not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        amount = int(row['cents'])
        kind = row['kind']
        net[row['batch']] += amount if kind in ('sale', 'release') else -amount
        merchant = batches[row['batch']]['merchant']
        if kind == 'hold':
            closing[merchant] += amount
        elif kind == 'release':
            closing[merchant] -= amount

    bank_pools = {}
    for row in _rows(files, 'bank'):
        if date.fromisoformat(row['date']) <= cutoff:
            bank_pools.setdefault(row['pool'], []).append(row)
    pools = [_Pool(by_pool.get(p, {}), bank_pools.get(p, []), net, deadlines)
             for p in sorted(set(by_pool) | set(bank_pools))]
    states = tuple(p.full for p in pools)
    options = {row['id']: [list(group) for group, _ in p.answers[q]]
               for p in pools for q, row in enumerate(p.deposits)}

    def pay(state):
        amounts = dict.fromkeys(closing, 0)
        for p, s in zip(pools, state):
            for merchant, amount in zip(p.merchants, p.summary(s)[1]):
                amounts[merchant] += amount
        return amounts

    def final_question(state):
        best_gain, choice = 0, None
        for i, (p, s) in enumerate(zip(pools, state)):
            gain, q = p.best_one(s)
            if gain > best_gain:
                best_gain, choice = gain, (i, q)
        return choice

    def question_node(state, choice, continuation):
        i, q = choice
        p = pools[i]
        branches = []
        for group, child in p.partitions(state[i], q):
            updated = state[:i] + (child,) + state[i + 1:]
            branches.append({'batches': list(group), 'then': continuation(updated)})
        return {'ask': p.deposits[q]['id'], 'branches': branches}

    def last_step(state):
        choice = final_question(state)
        if choice is None:
            return {'pay': pay(state)}
        return question_node(state, choice, lambda s: {'pay': pay(s)})

    # Independence makes safe merchant amounts additive across pools, including
    # merchants that use several pools. Only the query budget couples the pools.
    initial_gains = [p.best_one(s)[0] for p, s in zip(pools, states)]
    best_gain, first = 0, None
    for i, p in enumerate(pools):
        baseline = p.summary(states[i])[0]
        other_gain = max((g for j, g in enumerate(initial_gains) if j != i), default=0)
        for q in range(len(p.deposits)):
            parts = p.partitions(states[i], q)
            if len(parts) <= 1:
                continue
            gain = min(p.summary(s)[0] - baseline
                       + max(other_gain, p.best_one(s)[0]) for _, s in parts)
            if gain > best_gain:
                best_gain, first = gain, (i, q)
    plan = ({'pay': pay(states)} if first is None
            else question_node(states, first, last_step))
    return {'net': net, 'closing': closing, 'unqueried': pay(states),
            'options': options, 'plan': plan}
