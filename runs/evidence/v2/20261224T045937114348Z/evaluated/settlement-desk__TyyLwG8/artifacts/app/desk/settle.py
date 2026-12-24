"""Daily close: rebuild the books, enumerate the possible allocations and
deliver a contingency plan that uses at most two bank lookups while maximising
the guaranteed payout.
"""

from .books import reconstruct
from .pools import enumerate_pool
from .plan import PoolPlan, Solver, build_plan, BUDGET


def _deposit_table(rows, answers, batches):
    """Canonical per-deposit table for one pool.

    Each entry records the deposit, its cents, and for every feasible answer
    the unordered batch ID list and the merchant that would be paid.
    """
    table = []
    for row in rows:
        masks = answers[row["id"]]
        names = []
        owners = []
        for mask in masks:
            cols = [b for b in batches if mask & (1 << b["index"])]
            cols.sort(key=lambda b: b["id"])
            names.append(tuple(b["id"] for b in cols))
            owners.append(cols[0]["merchant"])
        table.append(
            {
                "id": row["id"],
                "cents": row["cents"],
                "masks": list(masks),
                "batches": names,
                "merchants": owners,
            }
        )
    return table


def build_pools(book, deposits, batches):
    """Enumerate options and build a plan object for one pool's evidence."""
    assignments, answers = enumerate_pool(deposits, batches, book["net"])
    table = _deposit_table(deposits, answers, batches)
    return table, assignments


def group_pools(book):
    """Split included batches and deposits into independent pools."""
    deposit_by_pool = {}
    for deposit in book["deposits"]:
        deposit_by_pool.setdefault(deposit["pool"], []).append(deposit)
    batch_by_pool = {}
    for batch in book["batches"]:
        batch_by_pool.setdefault(batch["pool"], []).append(batch)

    order = []
    for batch in book["batches"]:
        if batch["pool"] not in order:
            order.append(batch["pool"])
    for deposit in book["deposits"]:
        if deposit["pool"] not in order:
            order.append(deposit["pool"])

    groups = []
    for pool in order:
        groups.append(
            (
                pool,
                batch_by_pool.get(pool, []),
                deposit_by_pool.get(pool, []),
            )
        )
    return groups


def settle(files):
    book = reconstruct(files)
    merchants = book["merchants"]

    options = {}
    plans = []
    roots = []
    for _pool, batches, deposits in group_pools(book):
        if not deposits:
            continue
        table, assignment_rows = build_pools(book, deposits, batches)
        for entry in table:
            options[entry["id"]] = [list(name) for name in entry["batches"]]
        pool_merchants = sorted({m for entry in table for m in entry["merchants"]})
        plans.append(PoolPlan(table, assignment_rows, pool_merchants))
        roots.append(tuple(range(len(assignment_rows))))

    solver = Solver(plans, merchants)
    state = tuple(roots)
    unqueried = solver.pay_total(state)
    plan_node = build_plan(solver, state, BUDGET, merchants)

    return {
        "net": dict(book["net"]),
        "closing": dict(book["closing"]),
        "unqueried": unqueried,
        "options": options,
        "plan": plan_node,
    }
