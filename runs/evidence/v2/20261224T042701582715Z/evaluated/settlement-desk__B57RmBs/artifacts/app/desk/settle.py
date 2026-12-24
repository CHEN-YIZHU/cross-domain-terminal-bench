"""Exact allocation workpapers and a minimax two-receipt closing policy.

Pool assignments are kept separate. Conditioning a receipt affects only its
pool, so per-merchant minima add across pools, including for merchants that
operate in multiple pools.
"""
from .ledger import reconstruct


class _Pool:
    def __init__(self, batches, deposits, net):
        self.merchants = sorted({b[1] for b in batches.values()})
        merchant_index = {m: i for i, m in enumerate(self.merchants)}
        batch_index = {b: i for i, b in enumerate(sorted(batches))}
        self.deposits = deposits
        self.answers = []
        candidates = []
        for _, _, day, cents, eligible, memo in deposits:
            allowed = sorted(b for b in eligible if b in batches
                             and batches[b][2] <= day <= batches[b][3])
            sets = [(b,) for b in allowed if net[b] == cents]
            for i, a in enumerate(allowed):
                for b in allowed[i + 1:]:
                    if batches[a][1] == batches[b][1] and net[a] + net[b] == cents:
                        sets.append((a, b))
            if memo is not None:
                sets = [s for s in sets if s == memo]
            self.answers.append(sets)
            candidates.append([(sum(1 << batch_index[b] for b in s),
                                merchant_index[batches[s[0]][1]]) for s in sets])
        order = sorted(range(len(deposits)), key=lambda q: len(candidates[q]))
        assignment = [0] * len(deposits)
        totals = [0] * len(self.merchants)
        self.assignments = []
        self.totals = []

        def visit(depth, used):
            if depth == len(order):
                self.assignments.append(tuple(assignment))
                self.totals.append(tuple(totals))
                return
            q = order[depth]
            for answer, (bits, merchant) in enumerate(candidates[q]):
                if bits & used:
                    continue
                assignment[q] = answer
                totals[merchant] += deposits[q][3]
                visit(depth + 1, used | bits)
                totals[merchant] -= deposits[q][3]

        visit(0, 0)
        self.full = (1 << len(self.assignments)) - 1
        self.partitions = []
        for q, answers in enumerate(self.answers):
            masks = [0] * len(answers)
            for i, assignment in enumerate(self.assignments):
                masks[assignment[q]] |= 1 << i
            self.partitions.append([(answers[a], mask) for a, mask in enumerate(masks) if mask])
        self._safe = {}
        self._best = {}

    def safe(self, mask):
        if mask not in self._safe:
            remaining = mask
            minimum = None
            while remaining:
                bit = remaining & -remaining
                row = self.totals[bit.bit_length() - 1]
                if minimum is None:
                    minimum = list(row)
                else:
                    for i, value in enumerate(row):
                        if value < minimum[i]:
                            minimum[i] = value
                remaining ^= bit
            self._safe[mask] = (sum(minimum), tuple(minimum))
        return self._safe[mask]

    def outcomes(self, mask, q):
        return [(answer, part & mask) for answer, part in self.partitions[q] if part & mask]

    def best_one(self, mask):
        """Return the largest guaranteed improvement from one receipt."""
        if mask not in self._best:
            baseline = self.safe(mask)[0]
            gain, choice = 0, None
            for q in range(len(self.deposits)):
                parts = self.outcomes(mask, q)
                if len(parts) <= 1:
                    continue
                improvement = min(self.safe(part)[0] for _, part in parts) - baseline
                if improvement > gain:
                    gain, choice = improvement, q
            self._best[mask] = (gain, choice)
        return self._best[mask]


def settle(files):
    net, closing, batches, bank = reconstruct(files)
    pool_batches = {}
    pool_bank = {}
    for b, row in batches.items():
        pool_batches.setdefault(row[0], {})[b] = row
    for row in bank:
        pool_bank.setdefault(row[1], []).append(row)
    pools = [_Pool(pool_batches.get(p, {}), sorted(rows), net)
             for p, rows in sorted(pool_bank.items())]
    state = tuple(pool.full for pool in pools)

    def pay(masks):
        result = dict.fromkeys(closing, 0)
        for pool, mask in zip(pools, masks):
            for merchant, cents in zip(pool.merchants, pool.safe(mask)[1]):
                result[merchant] += cents
        return result

    def branch(masks, p, q, continuation):
        pool = pools[p]
        branches = []
        for answer, part in pool.outcomes(masks[p], q):
            updated = list(masks)
            updated[p] = part
            branches.append({'batches': list(answer), 'then': continuation(tuple(updated))})
        return {'ask': pool.deposits[q][0], 'branches': branches}

    def last(masks):
        best_gain, choice = 0, None
        for p, (pool, mask) in enumerate(zip(pools, masks)):
            gain, q = pool.best_one(mask)
            if gain > best_gain:
                best_gain, choice = gain, (p, q)
        if choice is None:
            return {'pay': pay(masks)}
        return branch(masks, *choice, lambda updated: {'pay': pay(updated)})

    baseline = sum(pool.safe(pool.full)[0] for pool in pools)
    gains = [pool.best_one(pool.full)[0] for pool in pools]
    best_score, first = baseline, None
    for p, pool in enumerate(pools):
        other_gain = max((gain for i, gain in enumerate(gains) if i != p), default=0)
        other_score = baseline - pool.safe(pool.full)[0]
        for q in range(len(pool.deposits)):
            outcomes = pool.outcomes(pool.full, q)
            if len(outcomes) <= 1:
                continue
            worst = min(other_score + pool.safe(part)[0]
                        + max(other_gain, pool.best_one(part)[0])
                        for _, part in outcomes)
            if worst > best_score:
                best_score, first = worst, (p, q)
    plan = {'pay': pay(state)} if first is None else branch(state, *first, last)
    options = {}
    for pool in pools:
        for q, row in enumerate(pool.deposits):
            options[row[0]] = [list(answer) for answer, _ in pool.partitions[q]]
    return {'net': net, 'closing': closing, 'unqueried': pay(state),
            'options': options, 'plan': plan}
