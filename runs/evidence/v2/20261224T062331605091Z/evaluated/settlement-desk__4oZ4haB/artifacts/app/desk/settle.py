"""Reconstruct a cutoff ledger and optimize a two-receipt closing policy.

Assignment uncertainty factors by pool. In particular, a merchant's minimum
across the full book is the sum of that merchant's pool minima, even when the
merchant appears in several pools. Pool states are bitsets of assignments.
"""
import csv
from io import StringIO
from datetime import date, timedelta
from functools import lru_cache


def settle(files):
    def read(name):
        return list(csv.DictReader(StringIO(files[name + '.csv'])))

    cutoff = date.fromisoformat(read('close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in read('holidays')}
    closing = {r['merchant']: int(r['opening']) for r in read('merchants')}
    merchants = sorted(closing)
    batches = {r['id']: r for r in read('batches')
               if date.fromisoformat(r['date']) <= cutoff}
    net = dict.fromkeys(batches, 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for r in read(name):
            if date.fromisoformat(r['received']) > cutoff:
                continue
            revision = int(r['revision'])
            old = latest.get(r['id'])
            if old is None or revision > old[0]:
                latest[r['id']] = (revision, r)
    for _, r in latest.values():
        if (r['status'] != 'posted' or r['batch'] not in batches
                or date.fromisoformat(r['date']) > cutoff):
            continue
        amount = int(r['cents'])
        kind = r['kind']
        net[r['batch']] += amount if kind in ('sale', 'release') else -amount
        if kind in ('hold', 'release'):
            closing[batches[r['batch']]['merchant']] += (
                amount if kind == 'hold' else -amount)

    ends = {}
    for bid, b in batches.items():
        day = date.fromisoformat(b['date'])
        count = 0
        while count < 2:
            day += timedelta(days=1)
            if day.weekday() < 5 and day not in holidays:
                count += 1
        ends[bid] = day

    pool_batches = {}
    pool_bank = {}
    for bid, b in batches.items():
        pool_batches.setdefault(b['pool'], []).append(bid)
    for r in read('bank'):
        if date.fromisoformat(r['date']) <= cutoff:
            pool_bank.setdefault(r['pool'], []).append(r)

    # Each pool records deposit answer partitions and merchant credit vectors.
    pools = []
    options = {}
    for pool in sorted(set(pool_batches) | set(pool_bank)):
        bids = sorted(pool_batches.get(pool, []))
        rows = sorted(pool_bank.get(pool, []), key=lambda r: r['id'])
        positions = {bid: i for i, bid in enumerate(bids)}
        candidates = []
        for r in rows:
            day = date.fromisoformat(r['date'])
            allowed = set(r['eligible'].split('|'))
            eligible = [bid for bid in bids if bid in allowed
                        and date.fromisoformat(batches[bid]['date']) <= day <= ends[bid]]
            amount = int(r['cents'])
            choices = [(bid,) for bid in eligible if net[bid] == amount]
            for i, a in enumerate(eligible):
                for b in eligible[i + 1:]:
                    if (batches[a]['merchant'] == batches[b]['merchant']
                            and net[a] + net[b] == amount):
                        choices.append((a, b))
            if r['memo']:
                memo = tuple(sorted(r['memo'].split('|')))
                choices = [choice for choice in choices if choice == memo]
            candidates.append([(sum(1 << positions[b] for b in choice), choice)
                               for choice in choices])

        order = sorted(range(len(rows)), key=lambda i: len(candidates[i]))
        assignments = []
        selected = [None] * len(rows)
        dead = set()

        def enumerate_assignments(depth, used):
            key = (depth, used)
            if key in dead:
                return False
            if depth == len(order):
                assignments.append(tuple(selected))
                return True
            found = False
            row_index = order[depth]
            for mask, choice in candidates[row_index]:
                if not mask & used:
                    selected[row_index] = choice
                    if enumerate_assignments(depth + 1, used | mask):
                        found = True
            if not found:
                dead.add(key)
            return found

        enumerate_assignments(0, 0)
        partitions = [{} for _ in rows]
        local_merchants = sorted({batches[b]['merchant'] for b in bids})
        local_index = {m: i for i, m in enumerate(local_merchants)}
        credits = []
        for a_index, assignment in enumerate(assignments):
            totals = [0] * len(local_merchants)
            for i, choice in enumerate(assignment):
                partitions[i][choice] = partitions[i].get(choice, 0) | (1 << a_index)
                totals[local_index[batches[choice[0]]['merchant']]] += int(rows[i]['cents'])
            credits.append(tuple(totals))
        for row, partition in zip(rows, partitions):
            options[row['id']] = [list(choice) for choice in sorted(partition)]
        pools.append((rows, partitions, local_merchants, credits))

    @lru_cache(None)
    def minimums(pool_index, mask):
        credits = pools[pool_index][3]
        result = None
        while mask:
            bit = mask & -mask
            vector = credits[bit.bit_length() - 1]
            if result is None:
                result = list(vector)
            else:
                for i, value in enumerate(vector):
                    if value < result[i]:
                        result[i] = value
            mask -= bit
        return tuple(result)

    @lru_cache(None)
    def local_score(pool_index, mask):
        return sum(minimums(pool_index, mask))

    initial = tuple((1 << len(p[3])) - 1 for p in pools)

    def payment(state):
        pay = dict.fromkeys(merchants, 0)
        for pi, mask in enumerate(state):
            for merchant, amount in zip(pools[pi][2], minimums(pi, mask)):
                pay[merchant] += amount
        return pay

    def answers(state, pi, ri):
        return [(choice, state[pi] & mask)
                for choice, mask in pools[pi][1][ri].items()
                if state[pi] & mask]

    def changed(state, pi, mask):
        return state[:pi] + (mask,) + state[pi + 1:]

    @lru_cache(None)
    def optimize(state, budget):
        baseline = sum(local_score(pi, mask) for pi, mask in enumerate(state))
        best, action = baseline, None
        for pi, pool in enumerate(pools):
            old_score = local_score(pi, state[pi])
            for ri in range(len(pool[0])):
                reachable = answers(state, pi, ri)
                # A certain answer gives no information and spends a lookup.
                if len(reachable) < 2:
                    continue
                worst = None
                for _, mask in reachable:
                    if budget == 1:
                        score = baseline - old_score + local_score(pi, mask)
                    else:
                        score = optimize(changed(state, pi, mask), budget - 1)[0]
                    worst = score if worst is None else min(worst, score)
                    if worst <= best:
                        break
                if worst > best:
                    best, action = worst, (pi, ri)
        return best, action

    def build(state, budget):
        if budget == 0:
            return {'pay': payment(state)}
        _, action = optimize(state, budget)
        if action is None:
            return {'pay': payment(state)}
        pi, ri = action
        return {
            'ask': pools[pi][0][ri]['id'],
            'branches': [
                {'batches': list(choice),
                 'then': build(changed(state, pi, mask), budget - 1)}
                for choice, mask in answers(state, pi, ri)
            ],
        }

    return {'net': net, 'closing': closing, 'unqueried': payment(initial),
            'options': options, 'plan': build(initial, 2)}
