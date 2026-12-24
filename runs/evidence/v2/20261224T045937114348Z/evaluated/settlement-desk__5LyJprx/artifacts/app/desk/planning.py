"""Choose the two-lookup contingency plan with the best guarantee.

Pools are independent, so the still-possible assignments of a pool form a
bitmask and the safe payment for a merchant across the whole book is the sum
of its pool-local minima.  A query only narrows one pool, so the best one
remaining question decomposes per pool, and a two-question plan is a root
question plus the best follow-up at each of its answers.  That keeps the
search tiny even when the Cartesian product of pools is astronomical.
"""


def _single_merchant(answer, batch_merchant):
    first = None
    for bid in answer:
        if first is None or bid < first:
            first = bid
    if first is None:
        return None
    return batch_merchant.get(first)


class PoolView(object):
    """One pool's feasible assignments, credits and answer cells as bitmasks."""

    __slots__ = ("name", "rows", "merchants", "vectors", "cells", "full")

    def __init__(self, model, deposit_cents, batch_merchant):
        self.name = model.pool
        self.rows = sorted(model.rows)

        merchants = set()
        for assignment in model.assigns:
            for answer in assignment.values():
                merchant = _single_merchant(answer, batch_merchant)
                if merchant is not None:
                    merchants.add(merchant)
        self.merchants = sorted(merchants)
        slot = dict((m, i) for i, m in enumerate(self.merchants))

        width = len(self.merchants)
        vectors = []
        for assignment in model.assigns:
            row = [0] * width
            for rid, answer in assignment.items():
                merchant = _single_merchant(answer, batch_merchant)
                if merchant is None:
                    continue
                row[slot[merchant]] += deposit_cents[rid]
            vectors.append(tuple(row))
        self.vectors = vectors

        self.cells = {}
        for rid in self.rows:
            table = {}
            for answer, mask in model.cells[rid].items():
                if mask:
                    table[answer] = mask
            self.cells[rid] = table

        self.full = (1 << len(model.assigns)) - 1


class Planner(object):
    def __init__(self, views, merchants):
        self.views = dict(views)
        self.names = sorted(self.views)
        self.merchants = list(merchants)
        self._mins = {}
        self._gain = {}
        self._value = {}

    # ---- pool-local safe maxima ---------------------------------------
    def mins(self, name, mask):
        key = (name, mask)
        cached = self._mins.get(key)
        if cached is not None:
            return cached
        view = self.views[name]
        width = len(view.merchants)
        low = None
        m = mask
        while m:
            bit = m & -m
            vector = view.vectors[bit.bit_length() - 1]
            if low is None:
                low = list(vector)
            else:
                for k in range(width):
                    if vector[k] < low[k]:
                        low[k] = vector[k]
            m ^= bit
        if low is None:
            low = [0] * width
        result = tuple(low)
        self._mins[key] = result
        return result

    def score(self, name, mask):
        return sum(self.mins(name, mask))

    def total(self, state):
        return sum(self.score(name, state[name]) for name in self.names)

    def pay(self, state):
        out = dict((m, 0) for m in self.merchants)
        for name in self.names:
            low = self.mins(name, state[name])
            for k, merchant in enumerate(self.views[name].merchants):
                out[merchant] += low[k]
        return out

    def cells(self, name, rid, mask):
        """Distinct reachable answers to row ``rid`` within ``mask``."""
        out = []
        for answer, cell in self.views[name].cells[rid].items():
            piece = cell & mask
            if piece:
                out.append((answer, piece))
        out.sort(key=lambda item: (len(item[0]), sorted(item[0])))
        return out

    # ---- one-question lookahead ---------------------------------------
    def gain(self, name, mask):
        """(best single-question gain in this pool, row achieving it)."""
        key = (name, mask)
        cached = self._gain.get(key)
        if cached is not None:
            return cached
        base = self.score(name, mask)
        best = 0
        best_row = None
        for rid in self.views[name].rows:
            cells = self.cells(name, rid, mask)
            if len(cells) < 2:
                continue
            worst = min(self.score(name, piece) for _, piece in cells)
            delta = worst - base
            if delta > best:
                best = delta
                best_row = rid
        result = (best, best_row)
        self._gain[key] = result
        return result

    def depth_one(self, state):
        """Worst-case total achievable with at most one question left."""
        base = self.total(state)
        extra = 0
        for name in self.names:
            delta, _ = self.gain(name, state[name])
            if delta > extra:
                extra = delta
        return base + extra

    def best_action(self, state, depth):
        """(worst-case total, (pool, row) or None) for a plan of ``depth``."""
        key = (tuple(state[name] for name in self.names), depth)
        cached = self._value.get(key)
        if cached is not None:
            return cached

        total = self.total(state)
        best_value = total
        best_action = None
        if depth == 1:
            for name in self.names:
                delta, rid = self.gain(name, state[name])
                if rid is not None and total + delta > best_value:
                    best_value = total + delta
                    best_action = (name, rid)
        elif depth > 1:
            for name in self.names:
                mask = state[name]
                for rid in self.views[name].rows:
                    cells = self.cells(name, rid, mask)
                    if len(cells) < 2:
                        continue
                    worst = None
                    for _, piece in cells:
                        child = dict(state)
                        child[name] = piece
                        if depth - 1 == 1:
                            value = self.depth_one(child)
                        else:
                            value, _ = self.best_action(child, depth - 1)
                        if worst is None or value < worst:
                            worst = value
                    if worst is not None and worst > best_value:
                        best_value = worst
                        best_action = (name, rid)

        result = (best_value, best_action)
        self._value[key] = result
        return result

    def tree(self, state, depth):
        if depth <= 0:
            return {"pay": self.pay(state)}
        _, action = self.best_action(state, depth)
        if action is None:
            return {"pay": self.pay(state)}
        name, rid = action
        branches = []
        for answer, piece in self.cells(name, rid, state[name]):
            child = dict(state)
            child[name] = piece
            branches.append(
                {
                    "batches": sorted(answer),
                    "then": self.tree(child, depth - 1),
                }
            )
        return {"ask": rid, "branches": branches}

    def root_state(self):
        return dict((name, self.views[name].full) for name in self.names)
