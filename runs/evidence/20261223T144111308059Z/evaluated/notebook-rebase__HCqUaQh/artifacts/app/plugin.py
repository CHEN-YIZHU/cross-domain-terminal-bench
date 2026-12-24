"""Safe quick-fix recovery for the Inkbook Markdown notebook editor."""

from copy import deepcopy

import workbench as wb


class _Protected:
    __slots__ = ("cell", "start", "end")

    def __init__(self, cell, start, end):
        self.cell = cell
        self.start = start
        self.end = end


class _Fix:
    __slots__ = ("view", "text", "write", "reads", "required", "alive")

    def __init__(self, view, text, write, reads, required):
        self.view = view
        self.text = text
        self.write = write
        self.reads = reads
        self.required = required
        self.alive = True


def _view_info(base, view, cache):
    if view in cache:
        return cache[view]
    views = base.get("views")
    if not isinstance(views, dict) or view not in views:
        cache[view] = None
        return None
    try:
        text = wb.virtual(base, view)
    except Exception:
        cache[view] = None
        return None
    data = text.encode("utf-8")
    segments = []
    pos = 0
    try:
        for cid in views[view]:
            body = base["cells"][cid]["body"]
            body_start = pos + len("-- ") + len(cid) + 1
            body_end = body_start + len(body)
            segments.append((cid, body_start, body_end))
            pos = body_end + 1
    except Exception:
        cache[view] = None
        return None
    info = (text, data, segments)
    cache[view] = info
    return info


def _map_span(info, span):
    if info is None:
        return None
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span[0], span[1]
    if type(a) is not int or type(b) is not int:
        return None
    text, data, segments = info
    n = len(data)
    if a < 0 or b <= a or b > n:
        return None
    try:
        ca = len(data[:a].decode("utf-8"))
        cb = len(data[:b].decode("utf-8"))
    except UnicodeDecodeError:
        return None
    if cb <= ca:
        return None
    if "\n" in text[ca:cb]:
        return None
    for cid, body_start, body_end in segments:
        if body_start <= ca and cb <= body_end:
            return cid, ca - body_start, cb - body_start, text[ca:cb]
    return None


def _parse_fix(base, fix, cache):
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    if not isinstance(view, str):
        return None
    info = _view_info(base, view, cache)
    if info is None:
        return None
    text = fix.get("text")
    if not isinstance(text, str) or text == "":
        return None
    if "\n" in text or "\r" in text:
        return None
    write = _map_span(info, fix.get("write"))
    if write is None:
        return None
    wcell, wstart, wend, wtarget = write
    if text == wtarget:
        return None
    reads_raw = fix.get("reads")
    if not isinstance(reads_raw, list):
        return None
    reads = []
    required = {wcell}
    for rspan in reads_raw:
        read = _map_span(info, rspan)
        if read is None:
            return None
        rcell, rstart, rend, _ = read
        reads.append(_Protected(rcell, rstart, rend))
        required.add(rcell)
    return _Fix(view, text, _Protected(wcell, wstart, wend), reads, required)


def _expire_from_splice(fix, cell, s, e, m):
    # Returns False if this splice destroys any protected character range.
    # Protected ranges only track characters that have not yet expired.
    if fix.alive:
        ranges = [fix.write] + fix.reads
    else:
        ranges = [p for p in fix.reads if p is not None]
    for idx, p in enumerate(ranges):
        if p.cell != cell:
            continue
        if e > s:
            # Deletion / replacement / overwrite.
            if s < p.end and e > p.start:
                if fix.alive:
                    return False
                ranges[idx] = None
                continue
            if e <= p.start:
                delta = m - (e - s)
                p.start += delta
                p.end += delta
        else:
            # Pure insertion (or an empty no-op splice).
            if m:
                if p.start < s < p.end:
                    if fix.alive:
                        return False
                    ranges[idx] = None
                    continue
                if s <= p.start:
                    p.start += m
                    p.end += m
    if not fix.alive:
        fix.reads = [p for p in fix.reads if p is not None]
    return True


def _evaluate(base, events, raw_fixes):
    version = len(events)
    if not isinstance(raw_fixes, list):
        return {"kind": "reject", "version": version}
    cache = {}
    fixes = []
    for raw in raw_fixes:
        parsed = _parse_fix(base, raw, cache)
        if parsed is None:
            return {"kind": "reject", "version": version}
        fixes.append(parsed)

    current = deepcopy(base)

    for event in events:
        op = event.get("op")
        if op == "splice":
            cell = event["cell"]
            body = current["cells"][cell]["body"]
            s = wb.offset(body, event["start"])
            e = wb.offset(body, event["end"])
            m = len(event["text"])
            for fix in fixes:
                if fix.alive and not _expire_from_splice(fix, cell, s, e, m):
                    fix.alive = False
            wb.apply(current, event)
        elif op == "drop":
            cell = event["cell"]
            for fix in fixes:
                if fix.write.cell == cell or any(
                    r.cell == cell for r in fix.reads
                ):
                    fix.alive = False
                else:
                    fix.reads = [r for r in fix.reads if r.cell != cell]
            wb.apply(current, event)
        else:
            wb.apply(current, event)

        # A view may never lose any required cell, even temporarily.
        for fix in fixes:
            if fix.alive:
                cells_now = current["views"].get(fix.view)
                if not cells_now or any(
                    req not in cells_now for req in fix.required
                ):
                    fix.alive = False

    for fix in fixes:
        if not fix.alive:
            return {"kind": "reject", "version": version}

    # Group write requests by their current physical target span.
    groups = {}  # (cell, start, end) -> [text, set(requesting views)]
    for fix in fixes:
        w = fix.write
        key = (w.cell, w.start, w.end)
        group = groups.get(key)
        if group is None:
            groups[key] = [fix.text, {fix.view}]
        else:
            if group[0] != fix.text:
                return {"kind": "reject", "version": version}
            group[1].add(fix.view)

    keys = list(groups.keys())
    for i in range(len(keys)):
        c1, s1, e1 = keys[i]
        for j in range(i + 1, len(keys)):
            c2, s2, e2 = keys[j]
            if c1 == c2 and max(s1, s2) < min(e1, e2):
                return {"kind": "reject", "version": version}

    # Every current view using a written cell must request that exact write.
    views_by_cell = {}
    for view, cells in current["views"].items():
        for cid in cells:
            views_by_cell.setdefault(cid, set()).add(view)

    for (cell, _start, _end), group in groups.items():
        text, requesting = group
        for view in views_by_cell.get(cell, ()):
            if view not in requesting:
                return {"kind": "reject", "version": version}

    edits = []
    for (cell, start, end), group in groups.items():
        text = group[0]
        try:
            file_name, p = wb.locate(current, cell, start)
            _, q = wb.locate(current, cell, end)
        except Exception:
            return {"kind": "reject", "version": version}
        if p[0] != q[0] or p[1] > q[1]:
            return {"kind": "reject", "version": version}
        edits.append(
            {
                "file": file_name,
                "start": p,
                "end": q,
                "text": text,
            }
        )

    # Right-to-left order within each file; harmless if the host sorts itself.
    edits.sort(key=lambda ed: (ed["file"], ed["start"][0], ed["start"][1]), reverse=True)
    return {"kind": "submit", "version": version, "edits": edits}


_state = None


def handle(message):
    global _state
    kind = message.get("kind") if isinstance(message, dict) else None
    if kind == "start":
        try:
            base = deepcopy(message["base"])
            fixes = deepcopy(message["fixes"])
            events = deepcopy(message["events"])
        except Exception:
            _state = None
            return {"kind": "reject", "version": 0}
        _state = {"base": base, "fixes": fixes, "events": events}
        try:
            return _evaluate(base, events, fixes)
        except Exception:
            return {"kind": "reject", "version": len(events)}
    if kind == "stale":
        if _state is None:
            try:
                events = list(message.get("events", []))
            except Exception:
                events = []
            return {"kind": "reject", "version": len(events)}
        try:
            extra = message.get("events", [])
            _state["events"].extend(deepcopy(extra))
        except Exception:
            pass
        try:
            return _evaluate(
                _state["base"], _state["events"], _state["fixes"]
            )
        except Exception:
            return {"kind": "reject", "version": len(_state["events"])}
    return {"kind": "reject", "version": 0}
