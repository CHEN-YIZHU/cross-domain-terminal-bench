"""Closing service: reconstruct the books and publish a contingency plan."""

from .books import all_merchants, build
from .pools import build_pools
from .solver import solve


def settle(files):
    book = build(files)
    merchants = all_merchants(book)
    pools = build_pools(book)
    planner, _value, plan = solve(pools, merchants)

    options = {}
    for pool in pools:
        for row, groups in zip(pool.rows, pool.row_groups):
            options[row] = sorted([list(candidate) for candidate, _mask in groups])

    unqueried = planner.mins(list(planner.full))

    net = dict((batch_id, int(value)) for batch_id, value in book.net.items())
    closing = dict((m, int(book.closing.get(m, 0))) for m in merchants)
    unq = dict((m, int(unqueried.get(m, 0))) for m in merchants)

    return {
        "net": net,
        "closing": closing,
        "unqueried": unq,
        "options": options,
        "plan": plan,
    }
