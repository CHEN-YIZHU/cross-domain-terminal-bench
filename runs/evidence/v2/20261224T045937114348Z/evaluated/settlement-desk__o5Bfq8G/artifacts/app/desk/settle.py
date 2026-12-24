"""Offline daily closing reconstruction and contingency planning."""

from .parse import (
    bank_of,
    batches_of,
    cutoff_of,
    events_of,
    holidays_of,
    merchants_of,
)
from .books import build_books
from .plan import (
    ClosingPlanner,
    active_merchant_list,
    build_pools,
    collect_options,
)


def settle(files):
    cutoff = cutoff_of(files)
    holidays = holidays_of(files)
    opening = merchants_of(files)
    batches = batches_of(files, cutoff)
    events = events_of(files, cutoff, batches)
    bank = bank_of(files, cutoff)

    merchants, net, closing, options_by_row = build_books(
        cutoff, holidays, opening, batches, events, bank
    )

    active_merchants = active_merchant_list(bank, options_by_row, batches)
    pools = build_pools(bank, options_by_row, batches)
    planner = ClosingPlanner(merchants, active_merchants, pools)
    options = collect_options(pools)

    plan = planner.plan()
    unqueried = planner.unqueried()

    return {
        "net": {bid: int(net[bid]) for bid in sorted(net)},
        "closing": {m: int(closing[m]) for m in merchants},
        "unqueried": {m: int(unqueried[m]) for m in merchants},
        "options": {
            bid: [[str(x) for x in group] for group in options[bid]]
            for bid in sorted(options)
        },
        "plan": plan,
    }
