"""Daily closing: rebuild the books, resolve the queue, plan the two lookups."""

from .ledger import build_books
from .planner import Planner, make_pools


def settle(files):
    """Return the workpapers and the contingency plan for one closing book."""
    book = build_books(files or {})
    batches = book["batches"]
    merchant_order = book["merchant_order"]

    pools = make_pools(batches, book["bank"])
    planner = Planner(pools, merchant_order)

    net = {}
    for bid in book["batch_order"]:
        net[bid] = book["net"][bid]

    closing = {}
    for merchant in merchant_order:
        closing[merchant] = book["closing"][merchant]

    unqueried = {}
    for merchant in merchant_order:
        unqueried[merchant] = planner.base_map[merchant]

    return {
        "net": net,
        "closing": closing,
        "unqueried": unqueried,
        "options": planner.options(),
        "plan": planner.plan(),
    }
