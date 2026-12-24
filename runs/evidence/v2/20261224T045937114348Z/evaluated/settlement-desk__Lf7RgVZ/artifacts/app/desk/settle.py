"""Reusable daily closing process.

``settle(files)`` consumes the raw export book available at cutoff (a mapping
of CSV basename to text) and returns one JSON-compatible dictionary holding

* ``net``        reconstructed net cents per included batch,
* ``closing``    closing reserve per merchant,
* ``unqueried``  per-merchant safe release maxima before any bank lookup,
* ``options``    every feasible batch set of every included deposit,
* ``plan``       an adaptive contingency plan using at most two bank lookups
                 that maximizes the worst-case guaranteed payout.
"""

from .allocate import analyze_pool
from .ledger import reconstruct
from .planner import PlanBuilder

__all__ = ["settle"]


def settle(files):
    """Build the closing workpapers and contingency plan from ``files``."""
    book = reconstruct(files)
    calendar = book["calendar"]
    net = book["net"]
    batches = book["batches"]
    closing = book["closing"]

    # Batches and included bank rows, grouped per pool in deterministic order.
    pool_batches = {}
    for bid in sorted(batches):
        batch = batches[bid]
        pool_batches.setdefault(batch["pool"], []).append(batch)
    pool_rows = {}
    for row in book["bank"]:
        pool_rows.setdefault(row["pool"], []).append(row)

    options = {}
    planner_pools = []
    for pool_name in sorted(set(pool_batches) | set(pool_rows)):
        pb = pool_batches.get(pool_name, [])
        rows = sorted(pool_rows.get(pool_name, []), key=lambda r: r["id"])
        analysis = analyze_pool(pool_name, pb, rows, calendar, net)
        for i, rid in enumerate(analysis["row_ids"]):
            options[rid] = [list(bs) for bs in analysis["row_answers"][i]]
        if analysis["row_ids"]:
            planner_pools.append(analysis)

    for row in book["bank"]:
        options.setdefault(row["id"], [])

    # Unqueried per-pool minima over the feasible local assignments.
    for pool in planner_pools:
        size = len(pool["merchants"])
        if pool["assign_pay"]:
            pool["base"] = [
                min(vec[pos] for vec in pool["assign_pay"]) for pos in range(size)
            ]
        else:
            pool["base"] = [0] * size

    merchants = sorted(
        set(book["merchants"]) | set(closing) | set(book["opening"])
    )

    builder = PlanBuilder(planner_pools, merchants)
    plan, _value = builder.solve(budget=2)
    unqueried = builder.leaf_pay(
        tuple(pool["full_mask"] for pool in planner_pools)
    )

    return {
        "net": dict((bid, int(net[bid])) for bid in sorted(net)),
        "closing": dict((m, int(closing.get(m, 0))) for m in merchants),
        "unqueried": dict((m, int(unqueried.get(m, 0))) for m in merchants),
        "options": dict((rid, options[rid]) for rid in sorted(options)),
        "plan": plan,
    }
