"""Exact allocation workpapers and a two-receipt minimax closing plan.

Local assignment sets are represented by integer bitsets. Independent pools
make merchant minima additive, including when a merchant spans several pools.
"""
from itertools import combinations
from .ledger import reconstruct


class Pool:
    def __init__(self, batch_ids, banks, batches, net, merchants):
        self.banks = banks
        self.merchants = merchants
        bits = {bid: 1 << i for i, bid in enumerate(batch_ids)}
        candidates = []
        for _, pool, day, cents, eligible, memo in banks:
            eligible = sorted(bid for bid in eligible if bid in bits
                              and batches[bid][0] == pool
                              and batches[bid][2] <= day <= batches[bid][3])
            choices = []
            for size in (1, 2):
                for ids in combinations(eligible, size):
                    if memo is not None and ids != memo:
                        continue
                    if len({batches[bid][1] for bid in ids}) != 1:
                        continue
                    if sum(net[bid] for bid in ids) == cents:
                        mask = sum(bits[bid] for bid in ids)
                        choices.append((ids, mask, batches[ids[0]][1]))
            candidates.append(choices)
        order = sorted(range(len(banks)), key=lambda i: len(candidates[i]))
        assignments = []
        chosen = [None] * len(banks)

        def visit(depth, used):
            if depth == len(order):
                assignments.append(tuple(chosen))
                return
            i = order[depth]
            for ids, mask, merchant in candidates[i]:
                if not used & mask:
                    chosen[i] = (ids, merchant)
                    visit(depth + 1, used | mask)

        visit(0, 0)
        self.full = (1 << len(assignments)) - 1
        self.parts = [dict() for _ in banks]
        self.totals = []
        for index, assignment in enumerate(assignments):
            totals = dict.fromkeys(merchants, 0)
            for i, (ids, merchant) in enumerate(assignment):
                self.parts[i][ids] = self.parts[i].get(ids, 0) | (1 << index)
                totals[merchant] += banks[i][3]
            self.totals.append(tuple(totals[m] for m in merchants))
        self.safe_cache = {}
        self.best_cache = {}

    def safe(self, mask):
        if mask not in self.safe_cache:
            remaining = mask
            result = None
            while remaining:
                bit = remaining & -remaining
                totals = self.totals[bit.bit_length() - 1]
                if result is None:
                    result = list(totals)
                else:
                    result = [min(x, y) for x, y in zip(result, totals)]
                remaining -= bit
            self.safe_cache[mask] = (tuple(result), sum(result))
        return self.safe_cache[mask]

    def answers(self, mask, row):
        return [(ids, mask & subset) for ids, subset in self.parts[row].items()
                if mask & subset]

    def best_one(self, mask):
        """Guaranteed additional payout and a best final question, if useful."""
        if mask not in self.best_cache:
            base = self.safe(mask)[1]
            best, action = 0, None
            for row in range(len(self.banks)):
                answers = self.answers(mask, row)
                if len(answers) < 2:
                    continue
                gain = min(self.safe(subset)[1] for _, subset in answers) - base
                if gain > best:
                    best, action = gain, row
            self.best_cache[mask] = best, action
        return self.best_cache[mask]


def settle(files):
    batches, net, closing, banks = reconstruct(files)
    merchants = sorted(closing)
    grouped = {}
    for bank in sorted(banks):
        grouped.setdefault(bank[1], []).append(bank)
    pools = []
    options = {}
    for name, rows in sorted(grouped.items()):
        ids = sorted(bid for bid, b in batches.items() if b[0] == name)
        pool = Pool(ids, rows, batches, net, merchants)
        pools.append(pool)
        for i, row in enumerate(rows):
            options[row[0]] = [list(answer) for answer in pool.parts[i]]
    masks = [pool.full for pool in pools]

    def payment(state):
        amounts = [0] * len(merchants)
        for pool, mask in zip(pools, state):
            amounts = [x + y for x, y in zip(amounts, pool.safe(mask)[0])]
        return dict(zip(merchants, amounts))

    def final_question(state):
        best, action = 0, None
        for p, (pool, mask) in enumerate(zip(pools, state)):
            gain, row = pool.best_one(mask)
            if gain > best:
                best, action = gain, (p, row)
        if action is None:
            return {'pay': payment(state)}
        return question(state, action, False)

    def question(state, action, has_second):
        p, row = action
        pool = pools[p]
        branches = []
        for ids, subset in pool.answers(state[p], row):
            after = list(state)
            after[p] = subset
            child = final_question(after) if has_second else {'pay': payment(after)}
            branches.append({'batches': list(ids), 'then': child})
        return {'ask': pool.banks[row][0], 'branches': branches}

    # After the first answer only that pool changes. The best last question
    # either refines that pool or realizes the best unchanged pool's gain.
    initial_gains = [pool.best_one(pool.full)[0] for pool in pools]
    best_gain, action = 0, None
    for p, pool in enumerate(pools):
        other_gain = max((gain for i, gain in enumerate(initial_gains) if i != p), default=0)
        base = pool.safe(pool.full)[1]
        for row in range(len(pool.banks)):
            answers = pool.answers(pool.full, row)
            if len(answers) < 2:
                continue
            gain = min(pool.safe(subset)[1] - base
                       + max(other_gain, pool.best_one(subset)[0])
                       for _, subset in answers)
            if gain > best_gain:
                best_gain, action = gain, (p, row)
    unqueried = payment(masks)
    plan = question(masks, action, True) if action is not None else {'pay': unqueried.copy()}
    return {'net': net, 'closing': closing, 'unqueried': unqueried,
            'options': options, 'plan': plan}
