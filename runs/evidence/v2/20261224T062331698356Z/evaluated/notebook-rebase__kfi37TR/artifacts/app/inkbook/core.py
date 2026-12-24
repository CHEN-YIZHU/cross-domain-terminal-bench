"""Core engine for the Inkbook lint quick-fix protocol.

Pure data in, pure data out.  Raw Markdown geometry (UTF-16 columns, fence
lines, indentation, per-cell line endings) is reconstructed from cell state so
host edit positions can be emitted without touching the trusted editor API.
"""


class Invalid(Exception):
    """The batch cannot be shown to be safe; the caller must reject it."""


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def u16(text):
    return len(text.encode("utf-16-le")) // 2


def body_offset(body, point):
    """Code point offset of a zero-based [line, UTF-16 column] in *body*."""
    line, col = point
    rows = body.split("\n")
    prefix = rows[line].encode("utf-16-le")[: 2 * col].decode("utf-16-le")
    return sum(len(r) + 1 for r in rows[:line]) + len(prefix)


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def copy_state(state):
    cells = dict(state.get("cells") or {})
    files = {name: list(ids) for name, ids in (state.get("files") or {}).items()}
    views = {name: list(ids) for name, ids in (state.get("views") or {}).items()}
    return {"files": files, "cells": cells, "views": views}


def apply_event(state, event):
    """Apply one authoritative user event to a working snapshot."""
    kind = event["op"]
    if kind == "view":
        cells = list(event["cells"])
        if cells:
            state["views"][event["view"]] = cells
        else:
            state["views"].pop(event["view"], None)
        return
    key = event["cell"]
    if kind == "splice":
        cell = dict(state["cells"][key])
        body = cell["body"]
        lo = body_offset(body, event["start"])
        hi = body_offset(body, event["end"])
        cell["body"] = body[:lo] + event["text"] + body[hi:]
        state["cells"][key] = cell
    elif kind == "style":
        cell = dict(state["cells"][key])
        cell["pad"] = event["pad"]
        cell["eol"] = event["eol"]
        cell["lead"] = event["lead"]
        state["cells"][key] = cell
    elif kind == "move":
        for ids in state["files"].values():
            if key in ids:
                ids.remove(key)
                break
        state["files"][event["file"]].insert(event["index"], key)
    elif kind == "drop":
        for ids in state["files"].values():
            if key in ids:
                ids.remove(key)
                break
        state["cells"].pop(key, None)
        for ids in state["views"].values():
            while key in ids:
                ids.remove(key)
    else:
        raise Invalid()


def replay(base, events):
    state = copy_state(base)
    for event in events:
        apply_event(state, event)
    return state


def virtual(state, view):
    cells = state["cells"]
    return "".join(
        "-- " + key + "\n" + cells[key]["body"] + "\n"
        for key in state["views"].get(view, [])
    )


# ---------------------------------------------------------------------------
# Byte range -> single body line
# ---------------------------------------------------------------------------


def prepare_view(state, view):
    """Bytes of one view's lint text plus per-cell body windows."""
    ids = state["views"].get(view)
    if not ids:
        raise Invalid()
    payload = virtual(state, view).encode("utf-8")
    layout = []
    cursor = 0
    for key in ids:
        body = state["cells"][key]["body"].encode("utf-8")
        mark = len(("-- " + key + "\n").encode("utf-8"))
        layout.append((key, cursor + mark, cursor + mark + len(body)))
        cursor += mark + len(body) + 1
    return payload, layout


def byte_slice(prepared, lo, hi):
    """Map a lint-text byte range to (cell, chunk, code-point span)."""
    payload, layout = prepared
    if lo < 0 or hi <= lo or hi > len(payload):
        raise Invalid()
    try:
        chunk = payload[lo:hi].decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid()
    for key, start, stop in layout:
        if start <= lo and hi <= stop:
            body = payload[start:stop]
            a = len(body[: lo - start].decode("utf-8"))
            b = len(body[: hi - start].decode("utf-8"))
            return key, chunk, (a, b)
    raise Invalid()


# ---------------------------------------------------------------------------
# Fix resolution against its diagnostic revision
# ---------------------------------------------------------------------------


def as_span(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    a, b = value
    if not is_int(a) or not is_int(b):
        return None
    return a, b


def resolve(fix, state):
    """Resolve a fix into per-cell protected spans: [{write, views, spans}]."""
    view = fix.get("view")
    if not isinstance(view, str) or view not in state["views"]:
        raise Invalid()
    text = fix.get("text")
    if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
        raise Invalid()
    write = as_span(fix.get("write"))
    if write is None:
        raise Invalid()
    reads = fix.get("reads", [])
    if not isinstance(reads, (list, tuple)):
        raise Invalid()
    wanted = [write]
    for span in reads:
        got = as_span(span)
        if got is None:
            raise Invalid()
        wanted.append(got)
    prepared = prepare_view(state, view)
    prot = []
    for index, (lo, hi) in enumerate(wanted):
        key, chunk, (a, b) = byte_slice(prepared, lo, hi)
        if chunk == "" or "\n" in chunk or "\r" in chunk:
            raise Invalid()
        if index == 0 and chunk == text:
            raise Invalid()
        prot.append([index == 0, key, a, b, chunk])
    return {"view": view, "text": text, "prot": prot}


# ---------------------------------------------------------------------------
# Surviving user events
# ---------------------------------------------------------------------------


def advance(live, event, state):
    """Shift protected spans across one event, dropping broken fixes."""
    op = event["op"]
    if op == "splice":
        key = event["cell"]
        body = state["cells"][key]["body"]
        lo = body_offset(body, event["start"])
        hi = body_offset(body, event["end"])
        text = event["text"]
        delta = len(text) - (hi - lo)
        replaced = hi > lo
        kept = []
        for fix in live:
            broken = False
            for item in fix["prot"]:
                if item[1] != key:
                    continue
                a, b = item[2], item[3]
                if replaced:
                    if lo < b and a < hi:
                        broken = True
                        break
                elif text and a < lo < b:
                    broken = True
                    break
            if broken:
                continue
            for item in fix["prot"]:
                if item[1] != key:
                    continue
                a, b = item[2], item[3]
                if replaced:
                    if a >= hi:
                        item[2] = a + delta
                        item[3] = b + delta
                elif text and a >= lo:
                    item[2] = a + len(text)
                    item[3] = b + len(text)
            kept.append(fix)
        return kept
    if op == "drop":
        key = event["cell"]
        return [f for f in live if not any(p[1] == key for p in f["prot"])]
    return live


def keeps_view(fix, state):
    """Every required cell of the selected view is still linked."""
    view = fix["view"]
    if view not in state["views"]:
        return False
    present = set(state["views"][view])
    for item in fix["prot"]:
        if item[1] not in present:
            return False
    return True


# ---------------------------------------------------------------------------
# Raw Markdown edit positions
# ---------------------------------------------------------------------------


def line_map(state):
    """cell -> [(filename, raw body line, pad)] for each body row."""
    cells = state["cells"]
    out = {}
    for name, ids in state["files"].items():
        line = 0
        for key in ids:
            rows = cells[key]["body"].split("\n")
            line += 2
            out[key] = [(name, line + i, cells[key]["pad"]) for i in range(len(rows))]
            line += len(rows) + 1
    return out


def make_edit(state, lookup, cell, a, b, text):
    body = state["cells"][cell]["body"]
    row = body.count("\n", 0, a)
    rowstart = body.rfind("\n", 0, a) + 1
    slot = lookup.get(cell)
    if slot is None or row >= len(slot):
        raise Invalid()
    name, raw_line, pad = slot[row]
    return {
        "file": name,
        "start": [raw_line, pad + u16(body[rowstart:a])],
        "end": [raw_line, pad + u16(body[rowstart:b])],
        "text": text,
    }


# ---------------------------------------------------------------------------
# Batch evaluation
# ---------------------------------------------------------------------------


def evaluate(base, events, fixes, version):
    count = len(events)

    order = []
    for index, fix in enumerate(fixes):
        if not isinstance(fix, dict):
            raise Invalid()
        revision = fix.get("revision", 0)
        if not is_int(revision) or not 0 <= revision <= count:
            raise Invalid()
        order.append((revision, index, fix))
    order.sort(key=lambda item: (item[0], item[1]))

    states = [copy_state(base)]
    for event in events:
        states.append(replay(states[-1], [event]))

    # Resolve each fix at its own revision, then carry its protection forward.
    live = []
    cursor = 0
    total = len(order)
    for revision in range(count + 1):
        state = states[revision]
        while cursor < total and order[cursor][0] == revision:
            live.append(resolve(order[cursor][2], state))
            cursor += 1
        if revision < count:
            live = advance(live, events[revision], state)
            after = states[revision + 1]
            live = [f for f in live if keeps_view(f, after)]

    final = states[count]
    live = [f for f in live if keeps_view(f, final)]
    if not live:
        return {"kind": "reject", "version": version}

    # Rebase surviving protections onto final coordinates and sanity-check them.
    lookup = line_map(final)
    plans = []
    for fix in live:
        cell, a, b = fix["prot"][0][1], fix["prot"][0][2], fix["prot"][0][3]
        if cell not in final["cells"]:
            raise Invalid()
        old = final["cells"][cell]["body"][a:b]
        if old != fix["prot"][0][4] or old == "" or "\n" in old or old == fix["text"]:
            raise Invalid()
        if cell not in final["views"].get(fix["view"], []):
            raise Invalid()
        for item in fix["prot"][1:]:
            rkey, ra, rb = item[1], item[2], item[3]
            if rkey not in final["cells"]:
                raise Invalid()
            if final["cells"][rkey]["body"][ra:rb] != item[4]:
                raise Invalid()
        plans.append({
            "view": fix["view"],
            "cell": cell,
            "a": a,
            "b": b,
            "new": fix["text"],
        })

    # A write may appear in several views; the physical target must agree.
    per_cell = {}
    for plan in plans:
        per_cell.setdefault(plan["cell"], []).append(plan)
    for group in per_cell.values():
        for i in range(len(group)):
            p = group[i]
            for j in range(i + 1, len(group)):
                q = group[j]
                if p["a"] == q["a"] and p["b"] == q["b"]:
                    if p["new"] != q["new"]:
                        raise Invalid()
                elif p["a"] < q["b"] and q["a"] < p["b"]:
                    raise Invalid()

    # Each view may only be touched by writes it asked for.
    for view, ids in final["views"].items():
        present = set(ids)
        requested = set()
        for plan in plans:
            if plan["view"] == view and plan["cell"] in present:
                requested.add((plan["cell"], plan["a"], plan["b"], plan["new"]))
        for plan in plans:
            if plan["cell"] not in present:
                continue
            if (plan["cell"], plan["a"], plan["b"], plan["new"]) not in requested:
                raise Invalid()

    edits = []
    seen = set()
    for plan in plans:
        edit = make_edit(final, lookup, plan["cell"], plan["a"], plan["b"], plan["new"])
        signature = (
            edit["file"],
            edit["start"][0],
            edit["start"][1],
            edit["end"][0],
            edit["end"][1],
            edit["text"],
        )
        if signature in seen:
            continue
        seen.add(signature)
        edits.append(edit)
    if not edits:
        return {"kind": "reject", "version": version}

    edits.sort(key=lambda e: (e["file"], e["start"], e["end"], e["text"]))
    for i, edit in enumerate(edits):
        if edit["start"] == edit["end"]:
            raise Invalid()
        for j in range(i + 1, len(edits)):
            nxt = edits[j]
            if nxt["file"] != edit["file"]:
                break
            if edit["start"] == nxt["start"]:
                raise Invalid()
            if edit["end"][0] > nxt["start"][0] or (
                edit["end"][0] == nxt["start"][0] and edit["end"][1] > nxt["start"][1]
            ):
                raise Invalid()

    return {"kind": "submit", "version": version, "edits": edits}
