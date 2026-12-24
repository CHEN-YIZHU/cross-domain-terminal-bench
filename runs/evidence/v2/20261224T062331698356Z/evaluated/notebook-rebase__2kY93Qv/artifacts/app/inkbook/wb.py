"""Access to the trusted host API in :mod:`workbench`.

The host module is authoritative.  A byte-for-byte compatible copy is used
only if the module cannot be reached, which keeps the package testable in
isolation.
"""

import sys

_MODULE = sys.modules.get("workbench")
if _MODULE is None:  # pragma: no cover - the host preloads or restores it
    try:
        import workbench as _MODULE
    except Exception:  # pragma: no cover
        _MODULE = None


def _units(s):
    return len(s.encode("utf-16-le")) // 2


def _offset(body, point):
    line, col = point
    rows = body.split("\n")
    prefix = rows[line].encode("utf-16-le")[: 2 * col].decode("utf-16-le")
    return sum(len(r) + 1 for r in rows[:line]) + len(prefix)


def _position(body, index):
    before = body[:index]
    return [before.count("\n"), _units(before.rsplit("\n", 1)[-1])]


def _virtual(state, view):
    return "".join(
        "-- " + c + "\n" + state["cells"][c]["body"] + "\n" for c in state["views"][view]
    )


def _render(state):
    files = {}
    for name, cells in state["files"].items():
        pieces = []
        for key in cells:
            c = state["cells"][key]
            rows = [c["lead"], "```sql #" + key]
            rows += [" " * c["pad"] + line for line in c["body"].split("\n")]
            rows.append("```")
            pieces.extend(r + c["eol"] for r in rows)
        files[name] = "".join(pieces)
    return files


def _locate(state, key, index):
    for file, cells in state["files"].items():
        line = 0
        for k in cells:
            c = state["cells"][k]
            if k == key:
                y, x = _position(c["body"], index)
                return file, [line + 2 + y, x + c["pad"]]
            line += 4 + c["body"].count("\n")
    raise KeyError(key)


def _apply(state, event):
    kind = event["op"]
    if kind == "view":
        if event["cells"]:
            state["views"][event["view"]] = list(event["cells"])
        else:
            state["views"].pop(event["view"], None)
        return
    k = event["cell"]
    c = state["cells"][k]
    if kind == "splice":
        s = c["body"]
        c["body"] = (
            s[: _offset(s, event["start"])] + event["text"] + s[_offset(s, event["end"]) :]
        )
    elif kind == "style":
        for field in ("pad", "eol", "lead"):
            c[field] = event[field]
    elif kind in ("move", "drop"):
        next(ids for ids in state["files"].values() if k in ids).remove(k)
        if kind == "move":
            state["files"][event["file"]].insert(event["index"], k)
        else:
            del state["cells"][k]
            for cells in state["views"].values():
                if k in cells:
                    cells.remove(k)
    else:
        raise ValueError(kind)


if _MODULE is not None:
    offset = _MODULE.offset
    position = _MODULE.position
    virtual = _MODULE.virtual
    render = _MODULE.render
    locate = _MODULE.locate
    apply = _MODULE.apply
else:  # pragma: no cover
    offset = _offset
    position = _position
    virtual = _virtual
    render = _render
    locate = _locate
    apply = _apply
