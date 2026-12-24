"""Adaptive contingency planner.

Pools are independent: a merchant's safe minimum in a global state is the sum,
over pools, of that merchant's minimum among the assignments that pool still
allows.  So the stop payout is a sum of per-pool totals, and a lookup's gain is
confined to the single pool it belongs to.

With no probabilities and at most ``depth`` lookups left, the maximin value of a
state is therefore

    stop(state)                                        if depth == 0
    max(stop(state), max_{pool q, row r} min_{answer a}
            V_{depth-1}(state with q narrowed to a))

and a one-lookup value collapses to ``stop + best gain`` because narrowing can
only raise safe minima.  That factorisation keeps the search tiny: only the
asked pool changes at each step, so the value of the rest of the book is fixed.
"""


class PoolScorer(object):
    """Cached per-merchant minima, totals and lookup gains for one pool."""

    def __init__(self, pool):
        self.pool = pool
        self.rows = list(pool.rows)
        self.size = len(pool.assignments)
        self.full = (1 << self.size) - 1 if self.size else 0
        self.merchants = list(pool.merchants)
        self.ladder = {}
        for merchant in self.merchants:
            groups = {}
            for index, credit in enumerate(pool.credits):
                value = credit.get(merchant, 0)
                groups[value] = groups.get(value, 0) | (1 << index)
            self.ladder[merchant] = sorted(groups.items())
        self._totals = {0: 0}
        self._mins = {0: dict((m, 0) for m in self.merchants)}
        self._gain = {}

    def total(self, mask):
        found = self._totals.get(mask)
        if found is not None:
            return found
        result = 0
        for merchant in self.merchants:
            for value, group in self.ladder[merchant]:
                if group & mask:
                    result += value
                    break
        self._totals[mask] = result
        return result

    def mins(self, mask):
        found = self._mins.get(mask)
        if found is not None:
            return found
        result = {}
        for merchant in self.merchants:
            chosen = 0
            for value, group in self.ladder[merchant]:
                if group & mask:
                    chosen = value
                    break
            result[merchant] = chosen
        self._mins[mask] = result
        return result

    def answers(self, mask, row):
        """Reachable answers to asking ``row`` as (batch set, narrowed mask)."""
        out = []
        for candidate, group in self.pool.row_groups[row]:
            narrowed = group & mask
            if narrowed:
                out.append((candidate, narrowed))
        return out

    def gain(self, mask, row):
        """Worst-case gain this pool can bank on asking ``row`` alone."""
        key = (mask, row)
        found = self._gain.get(key)
        if found is not None:
            return found
        result = 0
        answers = self.answers(mask, row)
        if len(answers) > 1:
            worst = None
            for _candidate, narrowed in answers:
                value = self.total(narrowed)
                if worst is None or value < worst:
                    worst = value
            result = worst - self.total(mask)
        self._gain[key] = result
        return result

    def best(self, mask, asked=frozenset()):
        """Best (gain, row index) from one further lookup in this pool."""
        best_gain = 0
        best_row = None
        for row in range(len(self.rows)):
            if self.rows[row] in asked:
                continue
            gain = self.gain(mask, row)
            if gain > best_gain:
                best_gain = gain
                best_row = row
        return best_gain, best_row


class Planner(object):
    def __init__(self, pools, merchants):
        self.merchants = list(merchants)
        self.scorers = [PoolScorer(pool) for pool in pools]
        self.full = tuple(scorer.full for scorer in self.scorers)
        self._value = {}

    # -- aggregates -------------------------------------------------------
    def stop(self, masks):
        return sum(scorer.total(mask) for scorer, mask in zip(self.scorers, masks))

    def mins(self, masks):
        result = dict((m, 0) for m in self.merchants)
        for scorer, mask in zip(self.scorers, masks):
            for merchant, value in scorer.mins(mask).items():
                result[merchant] = result.get(merchant, 0) + value
        return result

    def best_gains(self, masks, asked):
        return [scorer.best(mask, asked)[0] for scorer, mask in zip(self.scorers, masks)]

    def value(self, masks, depth, asked):
        key = (masks, depth, asked)
        found = self._value.get(key)
        if found is not None:
            return found
        base = self.stop(masks)
        best = base
        if depth > 0:
            gains = self.best_gains(masks, asked)
            order = sorted(range(len(gains)), key=lambda i: -gains[i])
            for index in order:
                scorer = self.scorers[index]
                mask = masks[index]
                others = 0
                for other in order:
                    if other != index and gains[other] > others:
                        others = gains[other]
                        break
                for row in range(len(scorer.rows)):
                    row_id = scorer.rows[row]
                    if row_id in asked:
                        continue
                    answers = scorer.answers(mask, row)
                    if len(answers) < 2:
                        continue
                    step_asked = asked | {row_id}
                    worst = None
                    for _candidate, narrowed in answers:
                        step = list(masks)
                        step[index] = narrowed
                        step = tuple(step)
                        total = self.stop(step)
                        if depth > 1:
                            inside, _r = scorer.best(narrowed, step_asked)
                            total += max(others, inside)
                        if worst is None or total < worst:
                            worst = total
                    if worst is not None and worst > best:
                        best = worst
        self._value[key] = best
        return best

    # -- plan construction ------------------------------------------------
    def leaf(self, masks):
        mins = self.mins(masks)
        return {"pay": dict((m, int(v)) for m, v in sorted(mins.items()))}

    def node(self, masks, depth, asked):
        best = self.stop(masks)
        move = None
        if depth > 0:
            gains = self.best_gains(masks, asked)
            order = sorted(range(len(gains)), key=lambda i: -gains[i])
            for index in order:
                scorer = self.scorers[index]
                mask = masks[index]
                others = 0
                for other in order:
                    if other != index and gains[other] > others:
                        others = gains[other]
                        break
                for row in range(len(scorer.rows)):
                    row_id = scorer.rows[row]
                    if row_id in asked:
                        continue
                    answers = scorer.answers(mask, row)
                    if len(answers) < 2:
                        continue
                    step_asked = asked | {row_id}
                    worst = None
                    for _candidate, narrowed in answers:
                        step = list(masks)
                        step[index] = narrowed
                        step = tuple(step)
                        if depth == 1:
                            total = self.stop(step)
                        else:
                            inside, _r = scorer.best(narrowed, step_asked)
                            total = self.stop(step) + max(others, inside)
                        if worst is None or total < worst:
                            worst = total
                    if worst is not None and worst > best:
                        best = worst
                        move = (index, row)
        if move is None:
            return self.leaf(masks)
        index, row = move
        return self.ask(masks, index, row, depth, asked)

    def ask(self, masks, index, row, depth, asked):
        scorer = self.scorers[index]
        row_id = scorer.rows[row]
        step_asked = asked | {row_id}
        branches = []
        for candidate, narrowed in scorer.answers(masks[index], row):
            step = list(masks)
            step[index] = narrowed
            step = tuple(step)
            branches.append(
                {"batches": list(candidate), "then": self.node(step, depth - 1, step_asked)}
            )
        branches.sort(key=lambda b: b["batches"])
        return {"ask": row_id, "branches": branches}

    def build(self, budget=2):
        return self.node(self.full, budget, frozenset())

    def optimum(self, budget=2):
        return self.value(self.full, budget, frozenset())


def solve(pools, merchants, budget=2):
    planner = Planner(pools, merchants)
    plan = planner.build(budget)
    return planner, planner.optimum(budget), plan
