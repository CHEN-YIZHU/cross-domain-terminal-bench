"""Contingency planning: up to two adaptive bank lookups.

Pools are independent and the safe payout is additive over pools: the minimum,
over a product of independent choices, of a sum, is the sum of the minima.  So

    total(state) = sum_pool pool_total(pool, mask)

A question about one deposit only narrows that deposit's pool, and the worst
case over its answers is a minimum over per-pool terms.  This lets the optimal
two-question plan be built from cached per-pool quantities instead of a search
over the (enormous) Cartesian product of global assignments.
"""

from __future__ import annotations


class Planner(object):
    """Optimal adaptive questioning over the independent pools."""

    __slots__ = (
        "pools",
        "merchants",
        "budget",
        "_pool_total",
        "_pool_value",
        "_one_query",
        "_state_vector",
        "_answers",
    )

    def __init__(self, pools, merchants, budget=2):
        self.pools = pools
        self.merchants = merchants
        self.budget = budget
        self._pool_total = {}
        self._pool_value = {}
        self._one_query = {}
        self._state_vector = {}
        self._answers = {}

    # -- per-pool aggregates, cached by (pool index, mask) -------------------
    def pool_value(self, pool_index, mask):
        key = (pool_index, mask)
        hit = self._pool_value.get(key)
        if hit is not None:
            return hit
        pool = self.pools[pool_index]
        vectors = pool.vectors
        best = None
        index = 0
        bits = mask
        while bits:
            if bits & 1:
                vec = vectors[index]
                if best is None:
                    best = list(vec)
                else:
                    for position in range(len(vec)):
                        if vec[position] < best[position]:
                            best[position] = vec[position]
            bits >>= 1
            index += 1
        if best is None:
            best = [0] * len(pool.merchants)
        result = tuple(best)
        self._pool_value[key] = result
        return result

    def pool_total(self, pool_index, mask):
        key = (pool_index, mask)
        hit = self._pool_total.get(key)
        if hit is not None:
            return hit
        value = sum(self.pool_value(pool_index, mask))
        self._pool_total[key] = value
        return value

    def answers(self, pool_index, row_index, mask):
        """Distinct reachable answers to one question, with narrowed masks."""
        key = (pool_index, row_index, mask)
        hit = self._answers.get(key)
        if hit is not None:
            return hit
        out = []
        masks = self.pools[pool_index].option_masks[row_index]
        for option_index in range(len(masks)):
            narrowed = mask & masks[option_index]
            if narrowed:
                out.append((option_index, narrowed))
        self._answers[key] = out
        return out

    def one_query(self, pool_index, mask, excluded):
        """Best gain from a single final question inside one pool.

        Returns ``(gain, row_index)``; a non-positive gain means stopping, in
        which case ``row_index`` is -1.
        """
        key = (pool_index, mask, excluded)
        hit = self._one_query.get(key)
        if hit is not None:
            return hit
        pool = self.pools[pool_index]
        floor = self.pool_total(pool_index, mask)
        best = 0
        best_row = -1
        for row_index in range(len(pool.rows)):
            if row_index == excluded:
                continue
            branches = self.answers(pool_index, row_index, mask)
            if len(branches) < 2:
                continue
            worst = None
            for _option_index, narrowed in branches:
                value = self.pool_total(pool_index, narrowed)
                if worst is None or value < worst:
                    worst = value
            if worst is None:
                continue
            gain = worst - floor
            if gain > best:
                best = gain
                best_row = row_index
        result = (best, best_row)
        self._one_query[key] = result
        return result

    # -- whole-state helpers -------------------------------------------------
    def state_total(self, state):
        total = 0
        for pool_index, mask in enumerate(state):
            total += self.pool_total(pool_index, mask)
        return total

    def state_vector(self, state):
        hit = self._state_vector.get(state)
        if hit is not None:
            return hit
        totals = dict.fromkeys(self.merchants, 0)
        for pool_index, mask in enumerate(state):
            pool = self.pools[pool_index]
            values = self.pool_value(pool_index, mask)
            for position, merchant in enumerate(pool.merchants):
                totals[merchant] += values[position]
        self._state_vector[state] = totals
        return totals

    def best_final(self, state, exclude_pool=-1, exclude_row=-1):
        """Best single final question across the whole state.

        Returns ``(value, pool_index, row_index)`` where ``row_index`` is -1
        when stopping is at least as good as asking again.
        """
        total = self.state_total(state)
        best = total
        best_pool = -1
        best_row = -1
        for pool_index, mask in enumerate(state):
            excluded = exclude_row if pool_index == exclude_pool else -1
            gain, row_index = self.one_query(pool_index, mask, excluded)
            if row_index >= 0 and gain > 0 and total + gain > best:
                best = total + gain
                best_pool = pool_index
                best_row = row_index
        return best, best_pool, best_row

    # -- public result -------------------------------------------------------
    def root_state(self):
        return tuple(pool.full_mask for pool in self.pools)

    def unqueried(self):
        vector = self.state_vector(self.root_state())
        return {merchant: vector[merchant] for merchant in self.merchants}

    def plan(self):
        state = self.root_state()
        base = self.state_total(state)
        best = base
        best_pool = -1
        best_row = -1
        for pool_index, mask in enumerate(state):
            pool = self.pools[pool_index]
            for row_index in range(len(pool.rows)):
                branches = self.answers(pool_index, row_index, mask)
                if len(branches) < 2:
                    continue
                worst = None
                for _option_index, narrowed in branches:
                    child = self._child(state, pool_index, narrowed)
                    value, _p, _r = self.best_final(child, pool_index, row_index)
                    if worst is None or value < worst:
                        worst = value
                if worst is not None and worst > best:
                    best = worst
                    best_pool = pool_index
                    best_row = row_index
        if best_pool < 0:
            return {"pay": self._pay(state)}
        return self._ask(state, best_pool, best_row, self.budget - 1)

    def _ask(self, state, pool_index, row_index, remaining):
        pool = self.pools[pool_index]
        mask = state[pool_index]
        nodes = []
        for option_index, narrowed in self.answers(pool_index, row_index, mask):
            child = self._child(state, pool_index, narrowed)
            if remaining > 0:
                then = self._then(child, pool_index, row_index)
            else:
                then = {"pay": self._pay(child)}
            nodes.append((list(pool.option_batches[row_index][option_index]), then))
        nodes.sort(key=lambda item: item[0])
        return {
            "ask": pool.rows[row_index]["id"],
            "branches": [
                {"batches": batches, "then": then} for batches, then in nodes
            ],
        }

    def _then(self, state, exclude_pool, exclude_row):
        _value, pool_index, row_index = self.best_final(
            state, exclude_pool, exclude_row
        )
        if pool_index < 0:
            return {"pay": self._pay(state)}
        return self._ask(state, pool_index, row_index, 0)

    def _pay(self, state):
        vector = self.state_vector(state)
        return {merchant: vector[merchant] for merchant in self.merchants}

    @staticmethod
    def _child(state, pool_index, narrowed):
        return state[:pool_index] + (narrowed,) + state[pool_index + 1:]
