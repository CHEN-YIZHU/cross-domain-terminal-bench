"""Choose the arrow-optimal two-lookup plan and its workpapers."""

from .matching import build_pools


class _Pool(object):
    """Cached view of one pool's feasible assignments."""

    __slots__ = ("name", "rows", "n", "cells", "merchants", "groups", "_f", "_g")

    def __init__(self, model):
        self.name = model.pool
        self.rows = list(model.rows)
        self.n = len(model.assigns)
        self.merchants = []
        seen = set()
        for assignment in model.assigns:
            for answer in assignment.values():
                for bid in answer:
                    pass
        # credit recipients come from the row options themselves
        self._f = {}
        self._g = {}
        self.cells = {}
        for rid in self.rows:
            table = {}
            for answer, mask in model.cells[rid].items():
                table[answer] = mask
            self.cells[rid] = table
        self.groups = {}


def _sum_mask(pool, mask):
    total = 0
    m = mask
    while m:
        low = m & -m
        pool_n = low.bit_length() - 1
        total += 1
        m ^= low
    return total


class Planner(object):
    def __init__(self, pools, merchants, deposit_cents, batch_merchant):
        self.merchants = list(merchants)
        self.deposit_cents = deposit_cents
        self.batch_merchant = batch_merchant
        self.pools = {}
        for name, model in pools.items():
            self.pools[name] = model
        self.names = sorted(self.pools)
        self._f = {}
        self._g = {}
        self._credits = {}

    # ---- pool level primitive computations ----
    def assignments(self, name):
        return self.pools[name].assigns

    def credits(self, name):
        """Per assignment credit vector over self.merchants."""
        cached = self._credits.get(name)
        if cached is not None:
            return cached
        model = self.pools[name]
        index = dict((m, i) for i, m in enumerate(self.merchants))
        vectors = []
        for assignment in model.assigns:
            vector = [0] * len(self.merchants)
            for rid, answer in assignment.items():
                merchant = None
                for bid in answer:
                    merchant = self.batch_merchant[bid]
                    break
                if merchant is None:
                    continue
                vector[index[merchant]] = vector[index[merchant]] + self.deposit_cents[rid]
            vectors.append(tuple(vector))
        self._credits[name] = vectors
        return vectors

    def f(self, name, mask):
        """(sum of per-merchant minima, per-merchant minima tuple)."""
        cached = self._f.get((name, mask))
        if cached is not None:
            return cached
        vectors = self.credits(name)
        width = len(self.merchants)
        mins = None
        m = mask
        while m:
            low = m & -m
            idx = low.bit_length() - 1
            vector = vectors[idx]
            if mins is None:
                mins = list(vector)
            else:
                for k in range(width):
                    if vector[k] < mins[k]:
                        mins[k] = vector[k]
            m ^= low
        if mins is None:
            mins = [0] * width
        result = (sum(mins), tuple(mins))
        self._f[(name, mask)] = result
        return result

    def cells(self, name, mask, rid):
        out = []
        for answer, bm in self.pools[name].cells[rid].items():
            piece = bm & mask
            if piece:
                out.append((answer, piece))
        return out

    def gain(self, name, mask):
        """(best one-query gain inside this pool, row achieving it)."""
        cached = self._g.get((name, mask))
        if cached is not None:
            return cached
        base = self.f(name, mask)[0]
        best = 0
        best_row = None
        for rid in self.pools[name].rows:
            cells = self.cells(name, mask, rid)
            if len(cells) < 2:
                continue
            worst = min(self.f(name, piece)[0] for _, piece in cells)
            delta = worst - base
            if delta > best:
                best = delta
                best_row = rid
        result = (best, best_row)
        self._g[(name, mask)] = result
        return result

    def total(self, state):
        return sum(self.f(name, state[name])[0] for name in self.names)

    def pay(self, state):
        out = dict((m, 0) for m in self.merchants)
        for name in self.names:
            mins = self.f(name, state[name])[1]
            for k, m in enumerate(self.merchants):
                out[m] += mins[k]
        return out

    # ---- search ----
    def best_action(self, state, depth):
        total = self.total(state)
        if depth <= 0:
            return total, None
        best_value = total
        best_action = None
        if depth == 1:
            for name in self.names:
                delta, rid = self.gain(name, state[name])
                if rid is not None and total + delta > best_value:
                    best_value = total + delta
                    best_action = (name, rid)
            return best_value, best_action
        for name in self.names:
            base_pool = self.f(name, state[name])[0]
            for rid in self.pools[name].rows:
                cells = self.cells(name, state[name], rid)
                if len(cells) < 2:
                    continue
                worst = None
                for _, piece in cells:
                    child = dict(state)
                    child[name] = piece
                    value, _ = self.best_action(child, depth - 1)
                    if worst is None or value < worst:
                        worst = value
                if worst is not None and worst > best_value:
                    best_value = worst
                    best_action = (name, rid)
        return best_value, best_action

    def build(self, state, depth):
        _, action = self.best_action(state, depth)
        if action is None or depth <= 0:
            return {"pay": self.pay(state)}, self.total(state)
        name, rid = action
        cells = self.cells(name, state[name], rid)
        branches = []
        worst = None
        for answer, piece in sorted(cells, key=lambda item: (len(item[0]), sorted(item[0]))):
            child = dict(state)
            child[name] = piece
            node, value = self.build(child, depth - 1)
            if worst is None or value < worst:
                worst = value
            branches.append({"batches": sorted(answer), "then": node})
        return {"ask": rid, "branches": branches}, worst


def solve(deposits, batches, net, holidays, merchants):
    models = build_pools(deposits, batches, net, holidays)

    deposit_cents = {}
    for dep in deposits:
        deposit_cents[dep.id] = dep.cents
    batch_merchant = dict((ident, batch.merchant) for ident, batch in batches.items())

    planner = Planner(models, merchants, deposit_cents, batch_merchant)
    state = {}
    for name in planner.names:
        model = models[name]
        state[name] = (1 << len(model.assigns)) - 1

    pay = planner.pay(state)
    options = {}
    for dep in deposits:
        model = models.get(dep.pool)
        if model is None:
            options[dep.id] = []
        else:
            options[dep.id] = sorted(
                (sorted(answer) for answer in model.answers[dep.id]),
                key=lambda ids: (len(ids), ids),
            )

    plan, worst = planner.build(state, 2)
    return pay, options, plan, worst
