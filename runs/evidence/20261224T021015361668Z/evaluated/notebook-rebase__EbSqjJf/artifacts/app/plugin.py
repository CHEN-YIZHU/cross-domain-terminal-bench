"""Safe quick-fix recovery for the Inkbook Markdown notebook editor."""

import copy
from bisect import bisect_left, bisect_right

import workbench as wb

_SESSION = None


def _make_byte_starts(body):
    """Return byte offset of each character start, plus a sentinel end offset."""
    n = len(body)
    starts = [0] * (n + 1)
    pos = 0
    for i, ch in enumerate(body):
        starts[i] = pos
        o = ord(ch)
        if o < 0x80:
            pos += 1
        elif o < 0x800:
            pos += 2
        elif o < 0x10000:
            pos += 3
        else:
            pos += 4
    starts[n] = pos
    return starts


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _get_starts(session, cid):
    cache = session["starts"]
    starts = cache.get(cid)
    if starts is None:
        starts = _make_byte_starts(session["base"]["cells"][cid]["body"])
        cache[cid] = starts
    return starts


def _view_layout(session, view):
    layouts = session["layouts"]
    if view in layouts:
        return layouts[view]
    base = session["base"]
    if view not in base["views"]:
        layouts[view] = None
        return None
    segments = []
    body_starts = []
    byte_pos = 0
    for cid in base["views"][view]:
        bstarts = _get_starts(session, cid)
        wrapper_len = 3 + len(cid.encode("utf-8")) + 1  # "-- " + id + "\n"
        bstart = byte_pos + wrapper_len
        bend = bstart + bstarts[-1]
        segments.append((cid, bstart, bend, bstarts))
        body_starts.append(bstart)
        byte_pos = bend + 1  # trailing "\n"
    layout = {
        "segments": segments,
        "body_starts": body_starts,
        "total": byte_pos,
    }
    layouts[view] = layout
    return layout


def _map_span(session, view, span):
    """Map a UTF-8 byte span in base virtual(view) to (cell, char_a, char_b)."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span[0], span[1]
    if not _is_int(a) or not _is_int(b):
        return None
    layout = _view_layout(session, view)
    if layout is None:
        return None
    if a < 0 or a >= b or b > layout["total"]:
        return None
    if not layout["segments"]:
        return None
    idx = bisect_right(layout["body_starts"], a) - 1
    if idx < 0:
        return None
    cid, bstart, bend, bstarts = layout["segments"][idx]
    if not (bstart <= a and b <= bend):
        return None
    ra = a - bstart
    rb = b - bstart
    ia = bisect_left(bstarts, ra)
    if ia >= len(bstarts) or bstarts[ia] != ra:
        return None
    ib = bisect_left(bstarts, rb)
    if ib >= len(bstarts) or bstarts[ib] != rb:
        return None
    if ia >= ib:
        return None
    body = session["base"]["cells"][cid]["body"]
    sub = body[ia:ib]
    if "\n" in sub or "\r" in sub:
        return None
    return cid, ia, ib


def _build_fix_states(session, fixes):
    fix_states = []
    cell_spans = {}
    for fi, fix in enumerate(fixes):
        if not isinstance(fix, dict):
            return None
        # A fix's view must exist in the base state.
        if fix.get("view") not in session["base"]["views"]:
            return None
        view = fix.get("view")
        text = fix.get("text")
        if not isinstance(view, str):
            return None
        if not isinstance(text, str) or text == "":
            return None
        if "\n" in text or "\r" in text:
            return None
        mapped_write = _map_span(session, view, fix.get("write"))
        if mapped_write is None:
            return None
        wcid, wa, wb_ = mapped_write
        old_target = session["base"]["cells"][wcid]["body"][wa:wb_]
        if text == old_target:
            return None
        spans = []
        span_seen = {}
        write_span = [wcid, wa, wb_]
        spans.append(write_span)
        span_seen[(wcid, wa, wb_)] = write_span
        required = {wcid}
        reads = fix.get("reads", [])
        if reads is None:
            reads = []
        if not isinstance(reads, (list, tuple)):
            return None
        for rd in reads:
            mapped = _map_span(session, view, rd)
            if mapped is None:
                return None
            rcid, ra, rb = mapped
            required.add(rcid)
            key = (rcid, ra, rb)
            if key not in span_seen:
                sp = [rcid, ra, rb]
                span_seen[key] = sp
                spans.append(sp)
        fs = {
            "view": view,
            "text": text,
            "write": write_span,
            "spans": spans,
            "required": required,
            "expired": False,
            "old_target": old_target,
        }
        fix_idx = len(fix_states)
        fix_states.append(fs)
        for sp in spans:
            cell_spans.setdefault(sp[0], []).append((fix_idx, sp))
    return fix_states, cell_spans


def _check_views(session):
    views = session["state"]["views"]
    view_sets = {name: set(cells) for name, cells in views.items()}
    for fs in session["fix_states"]:
        if fs["expired"]:
            continue
        vset = view_sets.get(fs["view"])
        if vset is None or not fs["required"].issubset(vset):
            fs["expired"] = True


def _update_spans_for_splice(session, cid, s, e, text):
    delta = len(text) - (e - s)
    is_insert = (s == e)
    ins_len = len(text) if is_insert else 0
    for fix_idx, sp in session["cell_spans"].get(cid, ()):
        fs = session["fix_states"][fix_idx]
        if fs["expired"]:
            continue
        a, b = sp[1], sp[2]
        if not is_insert:
            # [s,e) removes/replaces original characters.
            if s < b and e > a:
                fs["expired"] = True
            elif e <= a:
                sp[1] = a + delta
                sp[2] = b + delta
        else:
            if ins_len:
                if a < s < b:
                    fs["expired"] = True
                elif s <= a:
                    sp[1] = a + ins_len
                    sp[2] = b + ins_len
            # Empty insertion is a no-op.


def _apply_event(session, event):
    state = session["state"]
    op = event.get("op")
    if op == "splice":
        cid = event["cell"]
        if cid not in state["cells"]:
            _check_views(session)
            return
        cell = state["cells"][cid]
        body = cell["body"]
        s = wb.offset(body, event["start"])
        e = wb.offset(body, event["end"])
        text = event.get("text", "")
        _update_spans_for_splice(session, cid, s, e, text)
        wb.apply(state, event)
    elif op == "drop":
        cid = event["cell"]
        # Any protected span physically in this cell is gone forever.
        for fix_idx, _sp in session["cell_spans"].get(cid, ()):
            session["fix_states"][fix_idx]["expired"] = True
        if cid in state["cells"]:
            wb.apply(state, event)
    elif op in ("style", "move", "view"):
        wb.apply(state, event)
    _check_views(session)


def _reject(version):
    return {"kind": "reject", "version": version}


def _respond(session, version):
    fix_states = session["fix_states"]
    for fs in fix_states:
        if fs["expired"]:
            return _reject(version)

    state = session["state"]
    views = state["views"]

    # Validate current write spans and collect all non-expired requests.
    requests = []  # (view, cell, a, b, text)
    for fs in fix_states:
        cell = fs["write"][0]
        a, b = fs["write"][1], fs["write"][2]
        if cell not in state["cells"]:
            return _reject(version)
        body = state["cells"][cell]["body"]
        if a < 0 or a >= b or b > len(body):
            return _reject(version)
        if body[a:b] != fs["old_target"]:
            return _reject(version)
        requests.append((fs["view"], cell, a, b, fs["text"]))

    # Merge identical source-span/replacement requests; reject conflicts.
    unique = {}  # (cell, a, b) -> text
    for _view, cell, a, b, text in requests:
        key = (cell, a, b)
        old = unique.get(key)
        if old is not None:
            if old != text:
                return _reject(version)
        else:
            unique[key] = text

    # Reject nonidentical overlapping write spans in the same cell.
    per_cell = {}
    for (cell, a, b), text in unique.items():
        per_cell.setdefault(cell, []).append((a, b))
    for cell, spans in per_cell.items():
        spans.sort()
        prev_b = None
        for a, b in spans:
            if prev_b is not None and a < prev_b:
                return _reject(version)
            prev_b = b

    # Every current view using a cell must request the exact same write.
    requested = set(requests)
    cell_views = {}
    for view, cells in views.items():
        for cid in cells:
            cell_views.setdefault(cid, set()).add(view)
    for (cell, a, b), text in unique.items():
        for view in cell_views.get(cell, ()):
            if (view, cell, a, b, text) not in requested:
                return _reject(version)

    # Produce raw Markdown host edits, one per unique write span.
    edits = []
    for (cell, a, b), text in unique.items():
        try:
            file, start = wb.locate(state, cell, a)
            file2, end = wb.locate(state, cell, b)
        except Exception:
            return _reject(version)
        if file != file2:
            return _reject(version)
        if start[0] != end[0] or start[1] > end[1]:
            return _reject(version)
        edits.append({"file": file, "start": start, "end": end, "text": text})

    # Group by file (first-seen order) and order each group right-to-left.
    order = {}
    for ed in edits:
        order.setdefault(ed["file"], []).append(ed)
    ordered = []
    for fn, eds in order.items():
        eds.sort(key=lambda e: (e["start"][0], e["start"][1]), reverse=True)
        ordered.extend(eds)
    return {"kind": "submit", "version": version, "edits": ordered}


def _handle_start(message):
    base = copy.deepcopy(message["base"])
    fixes_in = copy.deepcopy(message.get("fixes", []))
    events = message.get("events", [])
    if events is None:
        events = []
    version = len(events)

    session = {
        "base": base,
        "state": copy.deepcopy(base),
        "fix_states": [],
        "cell_spans": {},
        "starts": {},
        "layouts": {},
        "version": 0,
    }
    built = _build_fix_states(session, fixes_in)
    if built is None:
        return _reject(version)
    fix_states, cell_spans = built
    session["fix_states"] = fix_states
    session["cell_spans"] = cell_spans

    for ev in events:
        _apply_event(session, ev)
    session["version"] = version
    return session, _respond(session, version)


def _handle_stale(message):
    global _SESSION
    session = _SESSION
    events = message.get("events", [])
    if events is None:
        events = []
    if session is None:
        return _reject(len(events))
    for ev in events:
        _apply_event(session, ev)
    session["version"] += len(events)
    return _respond(session, session["version"])


def handle(message):
    global _SESSION
    kind = message.get("kind")
    if kind == "start":
        result = _handle_start(message)
        if isinstance(result, tuple):
            session, response = result
            _SESSION = session
            return response
        _SESSION = None
        return result
    if kind == "stale":
        return _handle_stale(message)
    return _reject(0)
