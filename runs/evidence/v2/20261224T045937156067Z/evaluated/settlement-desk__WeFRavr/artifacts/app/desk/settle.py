"""Reconstruct an as-of settlement and optimize two adaptive receipt queries."""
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
        for r in read(name):
            if date.fromisoformat(r['received']) > cutoff:
                continue
            key = r['id']
            if key not in latest or int(r['revision']) > int(latest[key]['revision']):
                latest[key] = r
    for r in latest.values():
        if (r['status'] != 'posted' or r['batch'] not in batches
                or date.fromisoformat(r['date']) > cutoff):
            continue
        amount = int(r['cents'])
        kind = r['kind']
        net[r['batch']] += amount if kind in ('sale', 'release') else -amount
        merchant = batches[r['batch']]['merchant']
        if kind == 'hold':
            closing[merchant] += amount
        elif kind == 'release':
            closing[merchant] -= amount

    ends = {}
    for bid, batch in batches.items():
        day = date.fromisoformat(batch['date'])
        start = day
        count = 0
        while count < 2:
            day += timedelta(days=1)
            if day.weekday() < 5 and day not in holidays:
                count += 1
        ends[bid] = (start, day)

    grouped = {}
    for r in read('bank'):
        day = date.fromisoformat(r['date'])
        if day <= cutoff:
            grouped.setdefault(r['pool'], []).append((r, day))

    pools = []
    options = {}
    for pool_name in sorted(grouped):
        rows = sorted(grouped[pool_name], key=lambda pair: pair[0]['id'])
        bids = sorted(b for b in batches if batches[b]['pool'] == pool_name)
        indices = {b: i for i, b in enumerate(bids)}
        candidates = []
        for row, day in rows:
            eligible = sorted({b for b in row['eligible'].split('|')
                               if b in indices and ends[b][0] <= day <= ends[b][1]})
            if row['memo']:
                sets = [tuple(sorted(set(row['memo'].split('|'))))]
            else:
                sets = [(b,) for b in eligible] + list(combinations(eligible, 2))
            valid = []
            for bs in sets:
                if (len(bs) not in (1, 2) or any(b not in eligible for b in bs)
                        or len({batches[b]['merchant'] for b in bs}) != 1
                        or sum(net[b] for b in bs) != int(row['cents'])):
                    continue
                mask = sum(1 << indices[b] for b in bs)
                valid.append((mask, bs, batches[bs[0]]['merchant']))
            candidates.append(valid)
        order = sorted(range(len(rows)), key=lambda j: len(candidates[j]))
        assignments = []
        chosen = [None] * len(rows)

        def enumerate_assignments(pos, used):
            if pos == len(order):
                assignments.append(tuple(chosen))
                return
            j = order[pos]
            for candidate in candidates[j]:
                if not used & candidate[0]:
                    chosen[j] = candidate
                    enumerate_assignments(pos + 1, used | candidate[0])

        enumerate_assignments(0, 0)
        pools.append(_Pool(rows, assignments))
        for j, (row, _) in enumerate(rows):
            options[row['id']] = [list(bs) for bs in pools[-1].answers[j]]

    initial = [p.full for p in pools]
    initial_scores = [p.score(s) for p, s in zip(pools, initial)]
    base = sum(initial_scores)
    initial_best = [p.best_one(s) for p, s in zip(pools, initial)]
    best_score = base
    root = None
    # For a first answer in pool i, every other pool is still in its
    # initial state. Only the best available second-query gain matters.
    for i, pool in enumerate(pools):
        outside_gain = max((v[0] for k, v in enumerate(initial_best) if k != i), default=0)
        for j in range(len(pool.rows)):
            parts = pool.partition(pool.full, j)
            if len(parts) <= 1:
                continue
            worst = min(base - initial_scores[i] + pool.score(s)
                        + max(outside_gain, pool.best_one(s)[0])
                        for _, s in parts)
            if worst > best_score:
                best_score = worst
                root = (i, j)

    def payment(states):
        pay = dict.fromkeys(closing, 0)
        for pool, state in zip(pools, states):
            for merchant, amount in pool.safe(state).items():
                pay[merchant] += amount
        return {'pay': pay}

    def finish(states):
        gain, choice = 0, None
        for i, (pool, state) in enumerate(zip(pools, states)):
            local_gain, j = pool.best_one(state)
            if local_gain > gain:
                gain, choice = local_gain, (i, j)
        if choice is None:
            return payment(states)
        i, j = choice
        branches = []
        for bs, sub in pools[i].partition(states[i], j):
            following = list(states)
            following[i] = sub
            branches.append({'batches': list(bs), 'then': payment(following)})
        return {'ask': pools[i].rows[j][0]['id'], 'branches': branches}

    if root is None:
        plan = payment(initial)
    else:
        i, j = root
        branches = []
        for bs, state in pools[i].partition(initial[i], j):
            following = list(initial)
            following[i] = state
            branches.append({'batches': list(bs), 'then': finish(following)})
        plan = {'ask': pools[i].rows[j][0]['id'], 'branches': branches}
    return {'net': net, 'closing': closing, 'unqueried': payment(initial)['pay'],
            'options': options, 'plan': plan}


class _Pool:
    def __init__(self, rows, assignments):
        self.rows = rows
        self.full = (1 << len(assignments)) - 1
        self.answers = [dict() for _ in rows]
        self.credits = []
        self.merchants = set()
        for index, assignment in enumerate(assignments):
            credit = {}
            for j, (_, bs, merchant) in enumerate(assignment):
                answers = self.answers[j]
                answers[bs] = answers.get(bs, 0) | (1 << index)
                credit[merchant] = credit.get(merchant, 0) + int(rows[j][0]['cents'])
                self.merchants.add(merchant)
            self.credits.append(credit)
        self._safe = {}
        self._scores = {}
        self._best = {}

    def partition(self, state, j):
        return [(bs, state & mask) for bs, mask in self.answers[j].items() if state & mask]

    def safe(self, state):
        if state not in self._safe:
            remaining = state
            result = None
            while remaining:
                bit = remaining & -remaining
                credit = self.credits[bit.bit_length() - 1]
                if result is None:
                    result = {m: credit.get(m, 0) for m in self.merchants}
                else:
                    for merchant in result:
                        result[merchant] = min(result[merchant], credit.get(merchant, 0))
                remaining -= bit
            self._safe[state] = result
            self._scores[state] = sum(result.values())
        return self._safe[state]

    def score(self, state):
        self.safe(state)
        return self._scores[state]

    def best_one(self, state):
        if state not in self._best:
            base = self.score(state)
            best = (0, None)
            for j in range(len(self.rows)):
                parts = self.partition(state, j)
                if len(parts) > 1:
                    gain = min(self.score(sub) for _, sub in parts) - base
                    if gain > best[0]:
                        best = (gain, j)
            self._best[state] = best
        return self._best[state]
