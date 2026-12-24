"""Contingency planning over the independent pool models.

A plan may ask at most two distinct deposits per path across the whole book,
choosing the second after seeing the first answer.  The objective is to
maximise the worst-case sum of per-merchant safe maxima over all reachable
leaves.

The search is exact.  With one question left the best achievable total is
`base + best single-pool gain`, since at most one pool can still be narrowed
and pools never interact.  With two questions left the first question lies in
one pool P, and each answer branch of P can then spend the remaining question
either inside P (narrowing further) or in whichever other pool gains most.
"""


class Planner:
    def __init__(self, books, models):
        self.books = books
        self.models = models
        self.pools = sorted(models)
        self.full = {p: models[p].full for p in self.pools}
        self.base = {p: models[p].value(models[p].full)[0] for p in self.pools}
        self.total0 = sum(self.base.values())
        self.merchants = self._merchants()

        # Best total reachable with one question left, spent in a whole pool.
        self.delta_full = {}
        self.index_full = {}
        for p in self.pools:
            val, index = self.one_query(p, self.full[p])
            self.delta_full[p] = val - self.base[p]
            self.index_full[p] = index

    # ------------------------------------------------------------------
    def _merchants(self):
        names = set(self.books.merchants)
        names.update(self.books.opening)
        for batch in self.books.batches.values():
            names.add(batch.merchant)
        for p in self.pools:
            names.update(self.models[p].merchants)
        return sorted(names)

    # ------------------------------------------------------------------
    def one_query(self, pool, subset):
        """(best value, deposit index) using at most one question in `pool`."""
        model = self.models[pool]
        best_val = model.value(subset)[0]
        best_index = None
        for i in range(len(model.deps)):
            groups = model.groups(subset, i)
            if len(groups) < 2:
                continue
            worst = None
            for _ans, gmask in groups:
                v = model.value(gmask)[0]
                if worst is None or v < worst:
                    worst = v
            if worst > best_val:
                best_val = worst
                best_index = i
        return best_val, best_index

    def best_other_delta(self, exclude):
        best = 0
        best_pool = None
        for p in self.pools:
            if p == exclude:
                continue
            gain = self.delta_full[p]
            if gain > best:
                best = gain
                best_pool = p
        return best, best_pool

    # ------------------------------------------------------------------
    def pay(self, state):
        """Per-merchant safe maxima for the current global state."""
        totals = {m: 0 for m in self.merchants}
        for p in self.pools:
            subset = state.get(p, self.full[p])
            model = self.models[p]
            _val, mins = model.value(subset)
            for idx, merchant in enumerate(model.merchants):
                totals[merchant] += mins[idx]
        return totals

    def leaf(self, state):
        return {"pay": self.pay(state)}

    # ------------------------------------------------------------------
    def second_node(self, pool, subset, state):
        """Node for a branch with one question left."""
        model = self.models[pool]
        cur_val = model.value(subset)[0]
        same_val, same_index = self.one_query(pool, subset)
        other_gain, other_pool = self.best_other_delta(pool)

        same_gain = same_val - cur_val if same_index is not None else 0
        if same_gain <= 0 and other_gain <= 0:
            return self.leaf(state)

        if same_gain >= other_gain:
            branches = []
            for ans, gmask in model.groups(subset, same_index):
                branch_state = dict(state)
                branch_state[pool] = gmask
                branches.append({"batches": list(ans),
                                 "then": self.leaf(branch_state)})
            return {"ask": model.deps[same_index].id, "branches": branches}

        omodel = self.models[other_pool]
        index = self.index_full[other_pool]
        branches = []
        for ans, gmask in omodel.groups(omodel.full, index):
            branch_state = dict(state)
            branch_state[other_pool] = gmask
            branches.append({"batches": list(ans),
                             "then": self.leaf(branch_state)})
        return {"ask": omodel.deps[index].id, "branches": branches}

    # ------------------------------------------------------------------
    def build(self):
        best_total = self.total0
        best_choice = None

        for p in self.pools:
            model = self.models[p]
            others = self.total0 - self.base[p]
            other_gain, _other_pool = self.best_other_delta(p)
            for i in range(len(model.deps)):
                groups = model.groups(self.full[p], i)
                if len(groups) < 2:
                    continue
                worst = None
                for _ans, gmask in groups:
                    local = model.value(gmask)[0]
                    continue_here = self.one_query(p, gmask)[0]
                    branch_total = others + max(continue_here, local + other_gain)
                    if worst is None or branch_total < worst:
                        worst = branch_total
                if worst > best_total:
                    best_total = worst
                    best_choice = (p, i)

        if best_choice is None:
            return self.leaf({}), self.total0

        pool, index = best_choice
        model = self.models[pool]
        branches = []
        for ans, gmask in model.groups(self.full[pool], index):
            state = dict(self.full)
            state[pool] = gmask
            branches.append({"batches": list(ans),
                             "then": self.second_node(pool, gmask, state)})
        return {"ask": model.deps[index].id, "branches": branches}, best_total
