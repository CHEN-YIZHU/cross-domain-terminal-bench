"""Enumerate the feasible bank-to-batch allocations supported by the evidence.

An included deposit is explained by exactly one or two whole eligible batches
of a single merchant whose nets sum to the deposit.  A batch may back at most
one deposit, and pools are independent apart from the global query budget.
"""

import itertools

from .books import settlement_window


class PoolModel(object):
    """Every feasible local assignment of one pool's deposits."""

    __slots__ = ("pool", "rows", "assigns", "answers", "cells")

    def __init__(self, pool, rows, assigns, answers, cells):
        self.pool = pool
        self.rows = rows
        self.assigns = assigns
        self.answers = answers
        self.cells = cells


def _candidate_answers(deposit, batches, net, windows):
    """All 1-or-2 batch sets that could explain ``deposit``."""
    eligible = []
    seen = set()
    for ident in deposit.eligible:
        if ident in seen:
            continue
        seen.add(ident)
        batch = batches.get(ident)
        if batch is None or batch.pool != deposit.pool:
            continue
        start, end = windows[ident]
        if not (start <= deposit.day <= end):
            continue
        eligible.append(ident)
    eligible.sort()

    def explains(ids):
        if len(ids) == 0 or len(ids) > 2:
            return False
        merchant = None
        total = 0
        for ident in ids:
            batch = batches[ident]
            if merchant is None:
                merchant = batch.merchant
            elif batch.merchant != merchant:
                return False
            total += net[ident]
        return total == deposit.cents

    if deposit.memo:
        memo = frozenset(deposit.memo)
        if not memo.issubset(set(eligible)) or not explains(memo):
            return []
        return [memo]

    out = []
    for size in (1, 2):
        for combo in itertools.combinations(eligible, size):
            if explains(combo):
                out.append(frozenset(combo))
    out.sort(key=lambda s: (len(s), sorted(s)))
    return out


def _enumerate_pool(rows, options):
    """Row id -> batch set, with batch sets pairwise disjoint.

    Batches are numbered so a set of used batches is a small integer bitmask,
    which keeps the backtracking bounded even in the densest pool shape.
    """
    ids = set()
    for rid in rows:
        for choice in options[rid]:
            ids.update(choice)
    batches = sorted(ids)
    bit_of = dict((ident, 1 << k) for k, ident in enumerate(batches))

    table = {}
    for rid in rows:
        table[rid] = [
            (choice, sum(bit_of[x] for x in choice)) for choice in options[rid]
        ]

    # Rows with the fewest options first narrows the search the most.
    order = sorted(rows, key=lambda rid: (len(table[rid]), rid))
    memo = {}

    def walk(index, used):
        key = (index, used)
        cached = memo.get(key)
        if cached is not None:
            return cached
        if index == len(order):
            result = ((),)
        else:
            pieces = []
            rid = order[index]
            for choice, bits in table[rid]:
                if bits & used:
                    continue
                for rest in walk(index + 1, used | bits):
                    pieces.append(((rid, choice),) + rest)
            result = tuple(pieces)
        memo[key] = result
        return result

    assigns = []
    for pairs in walk(0, 0):
        assigns.append(dict(pairs))
    assigns.sort(key=lambda a: sorted((rid, sorted(a[rid])) for rid in a))
    return assigns


def build_pools(deposits, batches, net, holidays):
    """Return {pool: PoolModel} for every pool holding an included deposit."""
    windows = {}
    for ident, batch in batches.items():
        windows[ident] = (batch.day, settlement_window(batch.day, holidays))

    by_pool = {}
    for dep in deposits:
        by_pool.setdefault(dep.pool, []).append(dep)

    models = {}
    for pool in sorted(by_pool):
        group = by_pool[pool]
        rows = [dep.id for dep in group]
        options = {}
        for dep in group:
            options[dep.id] = _candidate_answers(dep, batches, net, windows)
        assigns = _enumerate_pool(rows, options)

        cells = {}
        answers = {}
        for rid in rows:
            table = {}
            for index, assignment in enumerate(assigns):
                answer = assignment[rid]
                table[answer] = table.get(answer, 0) | (1 << index)
            cells[rid] = table
            answers[rid] = sorted(table, key=lambda s: (len(s), sorted(s)))
        models[pool] = PoolModel(pool, rows, assigns, answers, cells)
    return models
