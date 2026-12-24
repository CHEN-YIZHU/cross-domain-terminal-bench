"""Document primitives for Inkbook snapshots.

The editor's host owns the authoritative implementation (``workbench``).  When
that module is importable it is used directly; otherwise an identical local
copy of the primitives is used so the package also works standalone.
"""

from copy import deepcopy


def _fallback_units(text):
    return len(text.encode("utf-16-le")) // 2


def _fallback_offset(body, point):
    line, col = point
    rows = body.split("\n")
    prefix = rows[line].encode("utf-16-le")[: 2 * col].decode("utf-16-le")
    return sum(len(row) + 1 for row in rows[:line]) + len(prefix)


def _fallback_position(body, index):
    before = body[:index]
    return [before.count("\n"), _fallback_units(before.rsplit("\n", 1)[-1])]


def _fallback_virtual(state, view):
    return "".join(
        "-- " + key + "\n" + state["cells"][key]["body"] + "\n"
        for key in state["views"][view]
    )


def _fallback_render(state):
    files = {}
    for name, cells in state["files"].items():
        pieces = []
        for key in cells:
            cell = state["cells"][key]
            rows = [cell["lead"], "```sql #" + key]
            rows += [" " * cell["pad"] + line for line in cell["body"].split("\n")]
            rows.append("```")
            pieces.extend(row + cell["eol"] for row in rows)
        files[name] = "".join(pieces)
    return files


def _fallback_locate(state, key, index):
    """Body code point offset -> filename and raw [line, UTF-16 column]."""
    for name, cells in state["files"].items():
        line = 0
        for other in cells:
            cell = state["cells"][other]
            if other == key:
                row, col = _fallback_position(cell["body"], index)
                return name, [line + 2 + row, col + cell["pad"]]
            line += 4 + cell["body"].count("\n")
    raise KeyError(key)


def _fallback_apply(state, event):
    """Mutate one snapshot by one authoritative event."""
    kind = event["op"]
    if kind == "view":
        if event["cells"]:
            state["views"][event["view"]] = list(event["cells"])
        else:
            state["views"].pop(event["view"], None)
        return
    key = event["cell"]
    cell = state["cells"][key]
    if kind == "splice":
        body = cell["body"]
        start = _fallback_offset(body, event["start"])
        end = _fallback_offset(body, event["end"])
        cell["body"] = body[:start] + event["text"] + body[end:]
    elif kind == "style":
        for field in ("pad", "eol", "lead"):
            cell[field] = event[field]
    elif kind in ("move", "drop"):
        next(ids for ids in state["files"].values() if key in ids).remove(key)
        if kind == "move":
            state["files"][event["file"]].insert(event["index"], key)
        else:
            del state["cells"][key]
            for cells in state["views"].values():
                if key in cells:
                    cells.remove(key)
    else:
        raise ValueError(kind)


def _fallback_replay(base, events):
    result = deepcopy(base)
    for event in events:
        _fallback_apply(result, event)
    return result


_NAMES = ("units", "offset", "position", "virtual", "render", "locate", "apply", "replay")


def _host():
    try:
        import workbench
    except Exception:
        return None
    for name in _NAMES:
        if not hasattr(workbench, name):
            return None
    return workbench


_host_module = _host()

if _host_module is None:
    units = _fallback_units
    offset = _fallback_offset
    position = _fallback_position
    virtual = _fallback_virtual
    render = _fallback_render
    locate = _fallback_locate
    apply = _fallback_apply
    replay = _fallback_replay
else:
    units = _host_module.units
    offset = _host_module.offset
    position = _host_module.position
    virtual = _host_module.virtual
    render = _host_module.render
    locate = _host_module.locate
    apply = _host_module.apply
    replay = _host_module.replay
