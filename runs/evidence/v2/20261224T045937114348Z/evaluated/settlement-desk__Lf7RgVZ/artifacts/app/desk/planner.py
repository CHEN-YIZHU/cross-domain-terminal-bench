"""Contingency planning under a global bank-lookup budget.

Pools are independent: a pool's batches and deposits constrain each other and
nothing else.  The full assignments still consistent with the answers observed
so far are therefore exactly the Cartesian product of the surviving per-pool
local assignment sets.

Two facts make an exact adaptive plan cheap:

* A merchant's safe amount is the minimum over the product of assignments of
  its total credit.  That minimum splits into a sum of per-pool minima, so the
  guaranteed total is the sum of per-pool gains over the unqueried baseline.
* A state is only ever the tuple of per-pool surviving assignment bitmasks, and
  narrowing one pool leaves every other pool untouched.

The value function is computed once (memoised over states and remaining
budget) and the tree is then rendered by walking the state that attains that
value, so every leaf carries the exact per-merchant safe maxima for its leaf.
"""

__all__ = ["PlanBuilder"]

_BIG = 1 << 60


class PlanBuilder(object):
    """Exact adaptive planner spending at most ``budget`` bank lookups."""

    def __init__(self, pools, all_merchants):
        self.pools = list(pools)
        self.all_merchants = list(all_merchants)
        self._gain_vec = []
        self._gain_sum = []
        self._total_cache = {}
        self._value_cache = {}
        self.base_total = dict((m, 0) for m in self.all_merchants)
        for pool in self.pools:
            self._gain_vec.append({})
            self._gain_sum.append({})
            for pos, merchant in enumerate(pool["merchants"]):
                self.base_total[merchant] = (
                    self.base_total.get(merchant, 0) + pool["base"][pos]
                )
            full = pool["full_mask"]
            self._gain_vec[-1][full] = [0] * len(pool["merchants"])
            self._gain_sum[-1][full] = 0

    # ------------------------------------------------------------------
    # per-pool safe gain over the unqueried minimum
    # ------------------------------------------------------------------
    def gain_vec(self, pi, mask):
        cache = self._gain_vec[pi]
        hit = cache.get(mask)
        if hit is not None:
            return hit
        pool = self.pools[pi]
        pay = pool["assign_pay"]
        size = len(pool["merchants"])
        best = None
        remaining = mask
        while remaining:
            low = remaining & -remaining
            idx = low.bit_length() - 1
            remaining ^= low
            vec = pay[idx]
            if best is None:
                best = list(vec)
            else:
                for pos in range(size):
                    if vec[pos] < best[pos]:
                        best[pos] = vec[pos]
        if best is None:
            best = list(pool["base"])
        base = pool["base"]
        gain = [best[pos] - base[pos] for pos in range(size)]
        cache[mask] = gain
        return gain

    def gain(self, pi, mask):
        cache = self._gain_sum[pi]
        hit = cache.get(mask)
        if hit is None:
            hit = sum(self.gain_vec(pi, mask))
            cache[mask] = hit
        return hit

    def total(self, masks):
        """Guaranteed total (sum of per-merchant safe amounts) for ``masks``."""
        total = 0
        for pi, mask in enumerate(masks):
            total += self.gain(pi, mask)
        return total

    # ------------------------------------------------------------------
    # reachable answers of one deposit under the current mask
    # ------------------------------------------------------------------
    def reachable(self, pi, r, mask):
        row_masks = self.pools[pi]["row_masks"][r]
        out = []
        for a in range(len(row_masks)):
            inter = mask & row_masks[a]
            if inter:
                out.append((a, inter))
        return out

    # ------------------------------------------------------------------
    # leaf reporting
    # ------------------------------------------------------------------
    def leaf_pay(self, masks):
        pay = dict(self.base_total)
        for pi, mask in enumerate(masks):
            pool = self.pools[pi]
            vec = self.gain_vec(pi, mask)
            for pos, merchant in enumerate(pool["merchants"]):
                pay[merchant] = pay.get(merchant, 0) + vec[pos]
        return dict((m, int(pay.get(m, 0))) for m in self.all_merchants)

    # ------------------------------------------------------------------
    # value function
    # ------------------------------------------------------------------
    def value(self, masks, budget):
        best = self.total(masks)
        if budget <= 0:
            return best
        key = (masks, budget)
        hit = self._value_cache.get(key)
        if hit is not None:
            return hit
        if budget > 0:
            pools = self.pools
            for pi in range(len(pools)):
                cur = masks[pi]
                pool = pools[pi]
                prefix = masks[:pi]
                suffix = masks[pi + 1:]
                for r in range(len(pool["row_ids"])):
                    options = self.reachable(pi, r, cur)
                    if len(options) < 2:
                        continue
                    worst = _BIG
                    for _a, inter in options:
                        child = prefix + (inter,) + suffix
                        val = self.value(child, budget - 1)
                        if val < worst:
                            worst = val
                            if worst <= best:
                                break
                    if worst > best:
                        best = worst
        self._value_cache[key] = best
        return best

    # ------------------------------------------------------------------
    # tree rendering
    # ------------------------------------------------------------------
    def render(self, masks, budget):
        target = self.value(masks, budget)
        if budget <= 0 or target <= self.total(masks):
            return {"pay": self.leaf_pay(masks)}
        pools = self.pools
        for pi in range(len(pools)):
            cur = masks[pi]
            pool = pools[pi]
            prefix = masks[:pi]
            suffix = masks[pi + 1:]
            for r in range(len(pool["row_ids"])):
                options = self.reachable(pi, r, cur)
                if len(options) < 2:
                    continue
                values = []
                worst = _BIG
                for _a, inter in options:
                    child = prefix + (inter,) + suffix
                    val = self.value(child, budget - 1)
                    values.append(val)
                    if val < worst:
                        worst = val
                if worst != target:
                    continue
                branches = []
                for (a, inter), val in zip(options, values):
                    child = prefix + (inter,) + suffix
                    branches.append(
                        {
                            "batches": list(pool["row_answers"][r][a]),
                            "then": self.render(child, budget - 1),
                        }
                    )
                return {"ask": pool["row_ids"][r], "branches": branches}
        # unreachable in practice: fall back to the safe leaf
        return {"pay": self.leaf_pay(masks)}

    # ------------------------------------------------------------------
    # entry point
    # ------------------------------------------------------------------
    def solve(self, budget=2):
        masks = tuple(pool["full_mask"] for pool in self.pools)
        value = self.value(masks, budget)
        return self.render(masks, budget), value
