"""Local assignment workpapers and a two-receipt minimax policy."""
from datetime import date
from functools import lru_cache
from itertools import combinations


class Pool:
    def __init__(self, batches, banks, net, deadlines, merchants):
        self.banks = sorted(banks, key=lambda r: r['id'])
        batch_ids = sorted(batches)
        bit = {b: 1 << i for i, b in enumerate(batch_ids)}
        self.answers = []
        candidates = []
        owners = []
        for row in self.banks:
            day = date.fromisoformat(row['date'])
            eligible = sorted({b for b in row['eligible'].split('|')
                               if b in batches and deadlines[b][0] <= day <= deadlines[b][1]})
            memo = tuple(sorted(row['memo'].split('|'))) if row['memo'] else None
            choices = []
            for size in (1, 2):
                for group in combinations(eligible, size):
                    if memo is not None and group != memo:
                        continue
                    if len({batches[b]['merchant'] for b in group}) != 1:
                        continue
                    if sum(net[b] for b in group) == int(row['cents']):
                        choices.append(group)
            self.answers.append(choices)
            candidates.append([sum(bit[b] for b in group) for group in choices])
            owners.append([merchants.index(batches[group[0]]['merchant']) for group in choices])
        # Constrain the most selective deposits first, while preserving output indices.
        order = sorted(range(len(self.banks)), key=lambda i: len(candidates[i]))
        assignments = []
        totals = []
        chosen = [0] * len(self.banks)
        credited = [0] * len(merchants)

        def visit(depth, used):
            if depth == len(order):
                assignments.append(tuple(chosen))
                totals.append(tuple(credited))
                return
            i = order[depth]
            amount = int(self.banks[i]['cents'])
            for answer, mask in enumerate(candidates[i]):
                if mask & used:
                    continue
                chosen[i] = answer
                owner = owners[i][answer]
                credited[owner] += amount
                visit(depth + 1, used | mask)
                credited[owner] -= amount
        visit(0, 0)
        self.full = (1 << len(assignments)) - 1
        self.groups = []
        for i, choices in enumerate(self.answers):
            masks = [0] * len(choices)
            for j, assignment in enumerate(assignments):
                masks[assignment[i]] |= 1 << j
            self.groups.append(masks)
        self.totals = totals
        self.merchant_count = len(merchants)
        # Caches belong to this invocation, and never retain another book.
        self.safe = lru_cache(None)(self._safe)
        self.best = lru_cache(None)(self._best)

    def _safe(self, state):
        result = None
        while state:
            bit = state & -state
            total = self.totals[bit.bit_length() - 1]
            if result is None:
                result = list(total)
            else:
                for m, value in enumerate(total):
                    if value < result[m]:
                        result[m] = value
            state ^= bit
        return tuple(result)

    def branches(self, state, row):
        return [(a, state & mask) for a, mask in enumerate(self.groups[row]) if state & mask]

    def _best(self, state):
        """Best guaranteed improvement using one receipt, and its row index."""
        base = sum(self.safe(state))
        best_gain, best_row = 0, None
        for i in range(len(self.banks)):
            branches = self.branches(state, i)
            if len(branches) < 2:
                continue
            gain = min(sum(self.safe(s)) for _, s in branches) - base
            if gain > best_gain:
                best_gain, best_row = gain, i
        return best_gain, best_row


def plan(pools, merchants):
    states = [p.full for p in pools]

    def pay(current):
        vectors = [p.safe(s) for p, s in zip(pools, current)]
        return {'pay': {m: sum(v[i] for v in vectors) for i, m in enumerate(merchants)}}

    unqueried = pay(states)['pay']
    base = sum(unqueried.values())
    gains = [p.best(p.full)[0] for p in pools]
    best_score = base
    root = None
    for i, pool in enumerate(pools):
        other_gain = max((g for j, g in enumerate(gains) if j != i), default=0)
        local_base = sum(pool.safe(pool.full))
        for row in range(len(pool.banks)):
            branches = pool.branches(pool.full, row)
            if len(branches) < 2:
                continue
            score = min(base - local_base + sum(pool.safe(s))
                        + max(other_gain, pool.best(s)[0]) for _, s in branches)
            if score > best_score:
                best_score, root = score, (i, row)

    def ask(current, i, row, continuation):
        pool = pools[i]
        branches = []
        for answer, state in pool.branches(current[i], row):
            updated = list(current)
            updated[i] = state
            branches.append({'batches': list(pool.answers[row][answer]),
                             'then': continuation(updated)})
        return {'ask': pool.banks[row]['id'], 'branches': branches}

    def last(current):
        best_gain, choice = 0, None
        for i, (pool, state) in enumerate(zip(pools, current)):
            gain, row = pool.best(state)
            if gain > best_gain:
                best_gain, choice = gain, (i, row)
        return pay(current) if choice is None else ask(current, *choice, pay)

    tree = pay(states) if root is None else ask(states, *root, last)
    options = {}
    for pool in pools:
        for i, bank in enumerate(pool.banks):
            options[bank['id']] = [list(pool.answers[i][a])
                                   for a, _ in pool.branches(pool.full, i)]
    return unqueried, options, tree
