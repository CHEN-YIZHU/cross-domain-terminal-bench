"""Rebase protected half-open intervals, then coalesce physical fixes."""

from collections import defaultdict
from copy import deepcopy

import workbench as wb


def resolve(state, view, span):
    cursor = 0
    lo, hi = span
    for c in state["views"][view]:
        cursor += len(("-- " + c + "\n").encode())
        raw = state["cells"][c]["body"].encode()
        if cursor <= lo < hi <= cursor + len(raw):
            a, b = lo - cursor, hi - cursor
            if b"\n" in raw[a:b]:
                raise ValueError
            return [c, len(raw[:a].decode()), len(raw[:b].decode())]
        cursor += len(raw) + 1
    raise ValueError


def propose(base, changes, fixes):
    state = deepcopy(base)
    requests = []
    for tick in range(len(changes)+1):
        for f in fixes:
            if f.get("revision", 0) != tick:
                continue
            view = f["view"]
            ranges = [resolve(state, view, p) for p in [f["write"], *f["reads"]]]
            requests.append((view, f["text"], ranges))
        if tick == len(changes):
            break
        e = changes[tick]
        if e["op"] == "splice":
            s = state["cells"][e["cell"]]["body"]
            a, b = (wb.offset(s, e[k]) for k in ("start", "end"))
            shift = len(e["text"]) - (b - a)
            for _, _, ranges in requests:
                for r in ranges:
                    k, x, y = r
                    if k != e["cell"]:
                        continue
                    if b <= x:
                        r[1:] = x + shift, y + shift
                    elif a < y:
                        if a != b or e["text"]:
                            raise ValueError
        wb.apply(state, e)
        if e["op"] in ("view", "drop"):
            for view, _, rs in requests:
                if any(k not in state["views"].get(view, ()) for k, _, _ in rs):
                    raise ValueError

    grouped = defaultdict(set)
    for v, value, rs in requests:
        grouped[(*rs[0], value)].add(v)
    out = []
    previous = {}
    for (c, start, end, value), selected in sorted(grouped.items()):
        exposed = {v for v, cells in state["views"].items() if c in cells}
        if exposed != selected or previous.get(c, -1) > start:
            raise ValueError
        previous[c] = end
        name, p = wb.locate(state, c, start)
        _, q = wb.locate(state, c, end)
        out.append(dict(file=name, start=p, end=q, text=value))
    return out


def handle(message):
    global original, history, batch
    if message["kind"] == "start":
        original, batch, history = message["base"], message["fixes"], []
    history.extend(message["events"])
    try:
        result = propose(original, history, batch)
    except (ValueError, KeyError):
        return dict(kind="reject", version=len(history))
    return dict(kind="submit", version=len(history), edits=result)
