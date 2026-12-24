"""Optimal contingency plan with at most two bank lookups.

A full assignment is a product of independent per-pool assignments, so the set
of assignments still consistent with some answers is a product of per-pool
survivor sets.  A leaf's safe payout for a merchant is the minimum of their
credited deposits over that product; because the product is a Cartesian one,
that minimum decomposes into a sum of independent per-pool minima.  Both the
payout and the query answers therefore stay local to one pool, while the global
budget couples the pools.

With a budget of one lookup the best move is always inside the single pool with
the best local gain, which gives a closed form.  That closed form lets the
two-lookup recursion stay cheap: only first queries are enumerated explicitly,
and each resulting state is evaluated in closed form.
"""

BUDGET = 2


class PoolPlan:
    """Per-pool survivor bookkeeping and local safe payouts."""

    def __init__(self, deposits, assignments, merchants):
        # deposits[i] = {"id", "cents", "batches": [tuple...], "merchants": [...]}
        self.deposits = deposits
        self.assignments = assignments
        self.merchants = sorted(merchants)
        self.contribs = []
        for assignment in assignments:
            totals = {}
            for position, option in enumerate(assignment):
                deposit = deposits[position]
                merchant = deposit["merchants"][option]
                totals[merchant] = totals.get(merchant, 0) + deposit["cents"]
            self.contribs.append(totals)
        # option_for[position][assignment_index] = option index
        self.option_for = [
            [assignment[position] for assignment in assignments]
            for position in range(len(deposits))
        ]
        self._pay = {}
        self._splits = {}
        self._best = {}

    def pay(self, alive):
        """Per-merchant safe payout supported by this pool."""
        cached = self._pay.get(alive)
        if cached is not None:
            return cached
        out = {}
        for merchant in self.merchants:
            out[merchant] = min(self.contribs[a].get(merchant, 0) for a in alive)
        self._pay[alive] = out
        return out

    def base(self, alive):
        return sum(self.pay(alive).values())

    def splits(self, alive):
        """Deposits still uncertain, as (deposit_id, {option: child alive})."""
        cached = self._splits.get(alive)
        if cached is not None:
            return cached
        result = []
        for position, deposit in enumerate(self.deposits):
            options = self.option_for[position]
            groups = {}
            for a in alive:
                groups.setdefault(options[a], []).append(a)
            if len(groups) < 2:
                continue
            result.append(
                (deposit["id"], {k: tuple(v) for k, v in groups.items()})
            )
        result.sort(key=lambda item: item[0])
        self._splits[alive] = result
        return result

    def best_query(self, alive):
        """Best single local lookup: (gain, deposit_id, groups)."""
        cached = self._best.get(alive)
        if cached is not None:
            return cached
        here = self.base(alive)
        best = (0, None, None)
        for deposit_id, groups in self.splits(alive):
            worst = min(self.base(child) for child in groups.values())
            gain = worst - here
            if gain > best[0]:
                best = (gain, deposit_id, groups)
        self._best[alive] = best
        return best


class Solver:
    """Global plan optimisation over the product of per-pool survivor sets."""

    def __init__(self, plans, merchants):
        self.plans = plans
        self.merchants = merchants
        self._base = {}
        self._value = {}
        self._single = {}

    def base_total(self, state):
        cached = self._base.get(state)
        if cached is not None:
            return cached
        total = 0
        for index, plan in enumerate(self.plans):
            total += plan.base(state[index])
        self._base[state] = total
        return total

    def pay_total(self, state):
        out = {merchant: 0 for merchant in self.merchants}
        for index, plan in enumerate(self.plans):
            for merchant, cents in plan.pay(state[index]).items():
                out[merchant] = out.get(merchant, 0) + cents
        return out

    def best_single(self, state):
        """Best one-lookup move anywhere in the book from ``state``."""
        cached = self._single.get(state)
        if cached is not None:
            return cached
        best = (0, None)
        for index, plan in enumerate(self.plans):
            gain, deposit_id, groups = plan.best_query(state[index])
            if gain > best[0]:
                best = (gain, (index, deposit_id, groups))
        self._single[state] = best
        return best

    def value_one(self, state):
        """Best guaranteed payout with one lookup left."""
        return self.base_total(state) + self.best_single(state)[0]

    def value(self, state, budget):
        """Best guaranteed payout with ``budget`` lookups left, plus the move."""
        key = (state, budget)
        cached = self._value.get(key)
        if cached is not None:
            return cached
        base = self.base_total(state)
        if budget <= 0:
            result = (base, None)
            self._value[key] = result
            return result
        if budget == 1:
            gain, action = self.best_single(state)
            result = (base + gain, action if gain > 0 else None)
            self._value[key] = result
            return result
        best_value = base
        best_action = None
        for index, plan in enumerate(self.plans):
            for deposit_id, groups in plan.splits(state[index]):
                worst = None
                for child in groups.values():
                    nxt = state[:index] + (child,) + state[index + 1 :]
                    if budget - 1 == 1:
                        candidate = self.value_one(nxt)
                    else:
                        candidate = self.value(nxt, budget - 1)[0]
                    worst = candidate if worst is None else min(worst, candidate)
                if worst > best_value:
                    best_value = worst
                    best_action = (index, deposit_id, groups)
        result = (best_value, best_action)
        self._value[key] = result
        return result


def _option_batches(deposits, deposit_id, option):
    for deposit in deposits:
        if deposit["id"] == deposit_id:
            return deposit["batches"][option]
    return ()


def build_plan(solver, state, budget, merchants):
    """Build the required plan node for ``state`` with ``budget`` left."""
    _value, action = solver.value(state, budget)
    if action is None:
        return {"pay": solver.pay_total(state)}
    index, deposit_id, groups = action
    plan = solver.plans[index]
    remaining = budget - 1
    branches = []
    for option, child in groups.items():
        nxt = state[:index] + (child,) + state[index + 1 :]
        branches.append(
            {
                "batches": list(_option_batches(plan.deposits, deposit_id, option)),
                "then": build_plan(solver, nxt, remaining, merchants),
            }
        )
    branches.sort(key=lambda branch: branch["batches"])
    return {"ask": deposit_id, "branches": branches}
