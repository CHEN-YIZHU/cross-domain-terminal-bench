"""Closing process: rebuild the books, then plan at most two bank lookups."""

from .books import reconstruct
from .csvioutil import table
from .matching import build_pools
from .planning import Planner, PoolView


def _options(models, deposits):
    options = {}
    for dep in deposits:
        model = models.get(dep.pool)
        if model is None:
            options[dep.id] = []
            continue
        sets = model.answers.get(dep.id, [])
        options[dep.id] = sorted(
            (sorted(answer) for answer in sets),
            key=lambda ids: (len(ids), ids),
        )
    return options


def settle(files):
    books, merchants = reconstruct(files, table)
    models = build_pools(books.deposits, books.batches, books.net, books.holidays)

    deposit_cents = dict((dep.id, dep.cents) for dep in books.deposits)
    batch_merchant = dict(
        (ident, batch.merchant) for ident, batch in books.batches.items()
    )

    views = {}
    for name, model in models.items():
        views[name] = PoolView(model, deposit_cents, batch_merchant)

    planner = Planner(views, merchants)
    state = planner.root_state()

    return {
        "net": dict(books.net),
        "closing": dict(books.closing),
        "unqueried": planner.pay(state),
        "options": _options(models, books.deposits),
        "plan": planner.tree(state, 2),
    }
