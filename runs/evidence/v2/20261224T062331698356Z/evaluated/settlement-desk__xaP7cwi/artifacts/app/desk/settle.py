"""Public entry point: reconstruct the close and publish the contingency plan."""

from __future__ import annotations

from .alloc import build_pools
from .book import build_book
from .plan import Planner
from .tree import options_map


def settle(files):
    book = build_book(files)
    pools = build_pools(book)
    merchants = list(book.merchants)
    planner = Planner(pools, merchants)
    return {
        "net": {batch["id"]: book.net[batch["id"]] for batch in book.batches},
        "closing": {merchant: book.closing.get(merchant, 0) for merchant in merchants},
        "unqueried": planner.unqueried(),
        "options": options_map(book, pools),
        "plan": planner.plan(),
    }
