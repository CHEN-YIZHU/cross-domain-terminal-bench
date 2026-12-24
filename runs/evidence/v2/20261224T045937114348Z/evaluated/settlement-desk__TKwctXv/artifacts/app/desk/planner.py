"""Adaptive planning of up to two bank lookups across independent pools.

The objective is to maximise the worst-case sum of per-merchant safe payouts
over every reachable leaf of the decision tree.  Pools share no constraints
apart from the global query budget, so asking one deposit can only shrink the
evidence state of the pool that owns it.  That independence gives an exact
decomposition of the two-step lookahead without enumerating the full Cartesian
product of local assignments.
"""


class Planner(object):
    """Build the optimal adaptive lookup plan."""

    def __init__(self, pools, all_merchants):
        self.pools = list(pools)
        self.all_merchants = list(all_merchants)
        self.n = len(self.pools)
        self.full = tuple(pool.full_mask for pool in self.pools)
        self._total_cache = {}
        self._choice_cache = {}

    # -- state evaluation --------------------------------------------------
    def ptotal(self, pi, mask):
        key = (pi, mask)
        cached = self._total_cache.get(key)
        if cached is None:
            cached = self.pools[pi].total(mask)
            self._total_cache[key] = cached
        return cached

    def state_total(self, masks):
        total = 0
        for pi in range(self.n):
            total += self.ptotal(pi, masks[pi])
        return total

    def gain_one(self, pi, mask):
        key = (pi, mask)
        cached = self._choice_cache.get(key)
        if cached is None:
            cached = self.pools[pi].gain_one(mask)
            self._choice_cache[key] = cached
        return cached

    # -- policy ------------------------------------------------------------
    def choose(self, masks, budget):
        """Return (guaranteed_total, (pool_index, bank_row_id) or None)."""
        base = self.state_total(masks)
        best = base
        choice = None
        if budget <= 0:
            return best, choice

        # Precompute the best single-query gain available in each pool.
        pool_gains = [0] * self.n
        for pj in range(self.n):
            pool_gains[pj] = self.gain_one(pj, masks[pj])[0]

        if budget == 1:
            for pi in range(self.n):
                gain = pool_gains[pi]
                if gain > 0:
                    value = base + gain
                    if value > best:
                        best = value
                        choice = (pi, self.gain_one(pi, masks[pi])[1])
            return best, choice

        # budget >= 2: for each first query, the follow-up query is the best
        # single query available in the resulting state (in any pool).
        for pi in range(self.n):
            pool = self.pools[pi]
            cur = self.ptotal(pi, masks[pi])
            rest = base - cur
            # Best follow-up gain outside this pool does not depend on the answer.
            outside = 0
            for pj in range(self.n):
                if pj != pi and pool_gains[pj] > outside:
                    outside = pool_gains[pj]
            for rid in pool.rows:
                branches = pool.splits(masks[pi], rid)
                if len(branches) < 2:
                    continue
                worst = None
                for _cand, sub in branches:
                    follow, _row = self.gain_one(pi, sub)
                    if outside > follow:
                        follow = outside
                    value = rest + self.ptotal(pi, sub) + follow
                    if worst is None or value < worst:
                        worst = value
                if worst > best:
                    best = worst
                    choice = (pi, rid)
        return best, choice

    # -- tree rendering ----------------------------------------------------
    def pay_map(self, masks):
        pay = {merchant: 0 for merchant in self.all_merchants}
        for pi in range(self.n):
            values = self.pools[pi].value(masks[pi])
            for merchant, amount in values.items():
                pay[merchant] = pay.get(merchant, 0) + amount
        return pay

    def build(self, masks, budget):
        _value, choice = self.choose(masks, budget)
        if choice is None:
            return {"pay": self.pay_map(masks)}
        pi, rid = choice
        pool = self.pools[pi]
        branches = []
        for cand, sub in pool.splits(masks[pi], rid):
            child_masks = list(masks)
            child_masks[pi] = sub
            child = self.build(tuple(child_masks), budget - 1)
            branches.append({"batches": list(cand), "then": child})
        return {"ask": rid, "branches": branches}

    def plan(self):
        return self.build(self.full, 2)
