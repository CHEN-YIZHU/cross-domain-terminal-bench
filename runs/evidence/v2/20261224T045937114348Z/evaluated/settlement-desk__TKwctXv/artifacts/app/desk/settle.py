"""Public entry point: reconstruct the books and plan bank lookups."""

from .reconstruct import load_book
from .allocate import PoolModel
from .planner import Planner


def settle(files):
    book = load_book(files)

    row_cents = {row["id"]: row["cents"] for row in book.bank_rows}
    row_order = [row["id"] for row in book.bank_rows]

    pools = []
    pool_by_rows = {}
    for pool in sorted(book.pool_rows):
        rows = book.pool_rows[pool]
        row_map = {rid: row_cents[rid] for rid in rows}
        model = PoolModel(
            pool,
            rows,
            row_map,
            book.candidates,
            book.batch_merchant,
        )
        pools.append(model)
        pool_by_rows[pool] = model

    planner = Planner(pools, book.merchants)
    plan = planner.plan()
    unqueried = planner.pay_map(planner.full)

    # Options: distinct batch sets that occur in at least one feasible
    # assignment, deduplicated per included deposit.
    options = {}
    for rid in row_order:
        options[rid] = []
    for model in pools:
        for rid in model.rows:
            seen = set()
            listed = []
            for cand in model.answer_options.get(rid, ()):
                key = tuple(sorted(cand))
                if key in seen:
                    continue
                seen.add(key)
                listed.append(list(key))
            options[rid] = listed

    return {
        "net": {bid: int(book.nets[bid]) for bid in sorted(book.nets)},
        "closing": {m: int(book.closing[m]) for m in sorted(book.merchants)},
        "unqueried": {m: int(unqueried.get(m, 0)) for m in sorted(book.merchants)},
        "options": options,
        "plan": plan,
    }
