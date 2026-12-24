"""Closing process: rebuild the books, resolve allocations, plan bank lookups."""
from .csvutil import normalize
from .model import build_models
from .planner import Planner


def settle(files):
    """Return the workpapers and contingency plan for one closing book."""
    files = normalize(files)
    books, models = build_models(files)
    planner = Planner(books, models)

    merchants = planner.merchants
    net = {bid: books.net[bid] for bid in sorted(books.batches)}
    closing = {m: books.closing.get(m, 0) for m in merchants}
    unqueried = planner.pay({})

    options = {}
    for dep in books.deposits:
        model = models.get(dep.pool)
        index = None
        if model is not None:
            for j, other in enumerate(model.deps):
                if other.id == dep.id:
                    index = j
                    break
        sets = []
        if index is not None:
            for ans, _mask in model.groups(model.full, index):
                sets.append(list(ans))
        options[dep.id] = sets

    plan, _score = planner.build()

    return {
        "net": net,
        "closing": closing,
        "unqueried": unqueried,
        "options": options,
        "plan": plan,
    }
