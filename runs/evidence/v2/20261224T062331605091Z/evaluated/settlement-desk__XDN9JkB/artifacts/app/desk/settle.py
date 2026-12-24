"""Reconstruct an as-of ledger and optimize a two-receipt closing plan."""
import csv
from io import StringIO
from datetime import date, timedelta
from itertools import combinations


def _read(files, name):
    return list(csv.DictReader(StringIO(files[name + '.csv'])))


class _Pool:
    """Feasible local worlds, represented by bits in a state integer."""
    def __init__(self, batches, deposits, net, merchants, holidays):
        self.deposits = deposits
        index = {b['id']: i for i, b in enumerate(batches)}
        by_id = {b['id']: b for b in batches}
        end = {}
        for b in batches:
            day = date.fromisoformat(b['date'])
            count = 0
            while count < 2:
                day += timedelta(days=1)
                if day.weekday() < 5 and day not in holidays:
                    count += 1
            end[b['id']] = day
        candidates = []
        for d in deposits:
            day = date.fromisoformat(d['date'])
            eligible = sorted({bid for bid in d['eligible'].split('|')
                               if bid in by_id
                               and date.fromisoformat(by_id[bid]['date']) <= day <= end[bid]})
            if d['memo']:
                sets = [tuple(sorted(d['memo'].split('|'))) ]
            else:
                sets = [(bid,) for bid in eligible] + list(combinations(eligible, 2))
            opts = []
            for ids in sets:
                if not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids):
                    continue
                if not all(bid in eligible for bid in ids):
                    continue
                merchant = by_id[ids[0]]['merchant']
                if any(by_id[bid]['merchant'] != merchant for bid in ids):
                    continue
                if sum(net[bid] for bid in ids) != int(d['cents']):
                    continue
                mask = sum(1 << index[bid] for bid in ids)
                opts.append((ids, mask, merchants.index(merchant)))
            candidates.append(opts)
        worlds = []
        credits = []
        # Most constrained deposits first reduces unsuccessful search prefixes.
        order = sorted(range(len(deposits)), key=lambda q: len(candidates[q]))
        chosen = [None] * len(deposits)
        totals = [0] * len(merchants)

        def visit(pos, used):
            if pos == len(order):
                worlds.append(tuple(chosen))
                credits.append(tuple(totals))
                return
            q = order[pos]
            amount = int(deposits[q]['cents'])
            for ids, mask, merchant in candidates[q]:
                if used & mask:
                    continue
                chosen[q] = ids
                totals[merchant] += amount
                visit(pos + 1, used | mask)
                totals[merchant] -= amount
        visit(0, 0)
        self.full = (1 << len(worlds)) - 1
        self.credits = credits
        self.answer_masks = []
        for q in range(len(deposits)):
            answers = {}
            for w, assignment in enumerate(worlds):
                ids = assignment[q]
                answers[ids] = answers.get(ids, 0) | (1 << w)
            self.answer_masks.append(answers)
        self.safe_cache = {}
        self.gain_cache = {}

    def safe(self, state):
        if state not in self.safe_cache:
            remaining = state
            values = None
            while remaining:
                bit = remaining & -remaining
                row = self.credits[bit.bit_length() - 1]
                if values is None:
                    values = list(row)
                else:
                    values = [min(a, b) for a, b in zip(values, row)]
                remaining -= bit
            self.safe_cache[state] = (tuple(values), sum(values))
        return self.safe_cache[state]

    def parts(self, state, question):
        return [(ids, state & mask)
                for ids, mask in self.answer_masks[question].items() if state & mask]

    def gain(self, state):
        """Best guaranteed increase from at most one further receipt."""
        if state not in self.gain_cache:
            base = self.safe(state)[1]
            best, choice = 0, None
            for q in range(len(self.deposits)):
                parts = self.parts(state, q)
                if len(parts) < 2:
                    continue
                increase = min(self.safe(s)[1] for _, s in parts) - base
                if increase > best:
                    best, choice = increase, q
            self.gain_cache[state] = (best, choice)
        return self.gain_cache[state]


def settle(files):
    cutoff = date.fromisoformat(_read(files, 'close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in _read(files, 'holidays')}
    opening = {r['merchant']: int(r['opening']) for r in _read(files, 'merchants')}
    merchants = sorted(opening)
    closing = dict(opening)
    batches = {r['id']: r for r in _read(files, 'batches')
               if date.fromisoformat(r['date']) <= cutoff}
    net = dict.fromkeys(batches, 0)
    winners = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for r in _read(files, name):
            if date.fromisoformat(r['received']) > cutoff:
                continue
            old = winners.get(r['id'])
            if old is None or int(r['revision']) > int(old['revision']):
                winners[r['id']] = r
    signs = {'sale': 1, 'refund': -1, 'fee': -1, 'hold': -1, 'release': 1}
    for r in winners.values():
        if (r['status'] != 'posted' or r['batch'] not in batches
                or date.fromisoformat(r['date']) > cutoff):
            continue
        amount = int(r['cents'])
        net[r['batch']] += signs[r['kind']] * amount
        if r['kind'] in ('hold', 'release'):
            closing[batches[r['batch']]['merchant']] -= signs[r['kind']] * amount
    bank = [r for r in _read(files, 'bank') if date.fromisoformat(r['date']) <= cutoff]
    pool_ids = sorted({b['pool'] for b in batches.values()} | {d['pool'] for d in bank})
    pools = [_Pool([b for b in batches.values() if b['pool'] == p],
                   sorted([d for d in bank if d['pool'] == p], key=lambda d: d['id']),
                   net, merchants, holidays) for p in pool_ids]
    states = [p.full for p in pools]

    def pay(current):
        values = [0] * len(merchants)
        for p, s in zip(pools, current):
            local, _ = p.safe(s)
            values = [a + b for a, b in zip(values, local)]
        return dict(zip(merchants, values))

    unqueried = pay(states)
    options = {d['id']: [list(ids) for ids in p.answer_masks[q]]
               for p in pools for q, d in enumerate(p.deposits)}
    base = sum(unqueried.values())
    initial_gains = [p.gain(p.full)[0] for p in pools]
    best_score, first = base, None
    for i, p in enumerate(pools):
        other_gain = max((g for j, g in enumerate(initial_gains) if j != i), default=0)
        local_base = p.safe(p.full)[1]
        for q in range(len(p.deposits)):
            parts = p.parts(p.full, q)
            if len(parts) < 2:
                continue
            score = min(base - local_base + p.safe(s)[1]
                        + max(other_gain, p.gain(s)[0]) for _, s in parts)
            if score > best_score:
                best_score, first = score, (i, q)

    def last_question(current):
        best, choice = 0, None
        for i, (p, s) in enumerate(zip(pools, current)):
            gain, q = p.gain(s)
            if gain > best:
                best, choice = gain, (i, q)
        if choice is None:
            return {'pay': pay(current)}
        i, q = choice
        p = pools[i]
        branches = []
        for ids, s in p.parts(current[i], q):
            updated = list(current)
            updated[i] = s
            branches.append({'batches': list(ids), 'then': {'pay': pay(updated)}})
        return {'ask': p.deposits[q]['id'], 'branches': branches}

    if first is None:
        plan = {'pay': unqueried.copy()}
    else:
        i, q = first
        p = pools[i]
        branches = []
        for ids, s in p.parts(p.full, q):
            updated = list(states)
            updated[i] = s
            branches.append({'batches': list(ids), 'then': last_question(updated)})
        plan = {'ask': p.deposits[q]['id'], 'branches': branches}
    return {'net': net, 'closing': closing, 'unqueried': unqueried,
            'options': options, 'plan': plan}
