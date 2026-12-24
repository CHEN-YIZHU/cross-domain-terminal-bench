"""Safe quick-fix recovery for the Inkbook Markdown notebook editor.

The host calls ``handle(message)``.  A session starts with ``kind == "start"``
and may be resumed once with ``kind == "stale"`` after the editor interposes
more user events.  All diagnostics keep referring to the base lint text, so
this module tracks the identity of their protected read/write text through
every event before producing minimal physical Markdown edits.
"""

import bisect

import workbench as wb


_session = None


class _Range:
    __slots__ = ("fix", "cell", "start", "length", "alive", "orig")

    def __init__(self, fix, cell, start, length, orig):
        self.fix = fix
        self.cell = cell
        self.start = start
        self.length = length
        self.orig = orig
        self.alive = True


def _bump_bound(cell, total):
    return total


def _utf8_len(ch):
    return len(ch.encode("utf-8"))


def _evaluate(base, events, fixes):
    version = len(events)

    def reject():
        return {"kind": "reject", "version": version}

    body_bounds_cache = {}
    body_bytes_len_cache = {}
    prefix_bytes_len_cache = {}
    layout_cache = {}

    def body_bounds(cell):
        bounds = body_bounds_cache.get(cell)
        if bounds is not None:
            return bounds
        body = base["cells"][cell]["body"]
        arr = [0]
        total = 0
        for ch in body:
            total += _utf8_len(ch)
            arr.append(total)
        body_bounds_cache[cell] = arr
        body_bytes_len_cache[cell] = total
        return arr

    def body_bytes_len(cell):
        n = body_bytes_len_cache.get(cell)
        if n is None:
            bounds = body_bounds(cell)
            n = bounds[-1]
            body_bytes_len_cache[cell] = n
        return n

    def prefix_bytes_len(cell):
        n = prefix_bytes_len_cache.get(cell)
        if n is None:
            n = len(("-- " + cell + "\n").encode("utf-8"))
            prefix_bytes_len_cache[cell] = n
        return n

    def layout(view):
        cached = layout_cache.get(view)
        if cached is not None:
            return cached
        pos = 0
        out = []
        for cell in base["views"][view]:
            start = pos + prefix_bytes_len(cell)
            end = start + body_bytes_len(cell)
            out.append((cell, start, end))
            pos = end + 1  # the trailing LF in the virtual projection
        layout_cache[view] = out
        return out

    def byte_to_char(bounds, offset):
        idx = bisect.bisect_left(bounds, offset)
        if idx < len(bounds) and bounds[idx] == offset:
            return idx
        return None

    def parse_span(view_layout, span):
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            return None
        a, b = span
        if isinstance(a, bool) or isinstance(b, bool):
            return None
        if not isinstance(a, int) or not isinstance(b, int):
            return None
        if a < 0 or b <= a:
            return None
        for cell, body_start, body_end in view_layout:
            if body_start <= a and b <= body_end:
                bounds = body_bounds(cell)
                ca = byte_to_char(bounds, a - body_start)
                cb = byte_to_char(bounds, b - body_start)
                if ca is None or cb is None or ca >= cb:
                    return None
                target = base["cells"][cell]["body"][ca:cb]
                if "\n" in target or "\r" in target:
                    return None
                return cell, ca, cb, target
        return None

    # Validate every diagnostic against the base lint projection first.
    parsed = []
    for fix in fixes:
        if not isinstance(fix, dict):
            return reject()
        view = fix.get("view")
        if not isinstance(view, str) or view not in base.get("views", {}):
            return reject()
        text = fix.get("text")
        if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
            return reject()
        vlayout = layout(view)
        write = parse_span(vlayout, fix.get("write"))
        if write is None:
            return reject()
        cell, ca, cb, target = write
        if target == text:
            return reject()
        reads_in = fix.get("reads", [])
        if not isinstance(reads_in, list):
            return reject()
        reads = []
        for span in reads_in:
            got = parse_span(vlayout, span)
            if got is None:
                return reject()
            reads.append(got)
        parsed.append({
            "view": view,
            "text": text,
            "write": write,
            "reads": reads,
        })

    # Track each protected base character range through the user event history.
    ranges_by_cell = {}
    fix_ranges = []
    required_cells = []
    fix_views = []
    fix_expired = []

    for i, info in enumerate(parsed):
        wcell, ws, we, worig = info["write"]
        wr = _Range(i, wcell, ws, we - ws, worig)
        rlist = [wr]
        ranges_by_cell.setdefault(wcell, []).append(wr)
        req = {wcell}
        for rcell, rs, re, rorig in info["reads"]:
            rr = _Range(i, rcell, rs, re - rs, rorig)
            rlist.append(rr)
            ranges_by_cell.setdefault(rcell, []).append(rr)
            req.add(rcell)
        fix_ranges.append({"write": wr, "reads": rlist[1:]})
        required_cells.append(req)
        fix_views.append(info["view"])
        fix_expired.append(False)

    current = wb.replay(base, [])  # a deep copy of the base snapshot
    view_sets = None
    if not parsed:
        # No diagnostics: nothing needs to be written.
        return {"kind": "submit", "version": version, "edits": []}

    for event in events:
        op = event.get("op")
        if op == "splice":
            cell = event["cell"]
            c = current["cells"][cell]
            old_body = c["body"]
            s = wb.offset(old_body, event["start"])
            e = wb.offset(old_body, event["end"])
            ins = event["text"]
            ins_len = len(ins)
            # A completely empty no-op splice changes no characters.
            if not (s == e and ins_len == 0):
                for r in ranges_by_cell.get(cell, ()):
                    if not r.alive:
                        continue
                    a = r.start
                    b = r.start + r.length
                    if s < b and e > a:
                        r.alive = False
                        fix_expired[r.fix] = True
                    elif e <= a:
                        r.start += ins_len - (e - s)
                    elif s >= b:
                        pass
                    else:
                        r.alive = False
                        fix_expired[r.fix] = True
            wb.apply(current, event)
        else:
            if op == "drop":
                cell = event.get("cell")
                for r in ranges_by_cell.get(cell, ()):
                    if r.alive:
                        r.alive = False
                        fix_expired[r.fix] = True
            wb.apply(current, event)
            if op in ("view", "drop"):
                view_sets = {
                    name: set(cells) for name, cells in current["views"].items()
                }
        if op in ("view", "drop") and view_sets is not None:
            for i, req in enumerate(required_cells):
                if fix_expired[i]:
                    continue
                if not req.issubset(view_sets.get(fix_views[i], ())):
                    fix_expired[i] = True

    # Every diagnostic must still have all of its protected characters intact.
    for i in range(len(parsed)):
        if fix_expired[i]:
            return reject()
    for ranges in fix_ranges:
        for r in (ranges["write"],) + tuple(ranges["reads"]):
            if not r.alive:
                return reject()
            cell_obj = current["cells"].get(r.cell)
            if cell_obj is None:
                return reject()
            body = cell_obj["body"]
            end = r.start + r.length
            if r.start < 0 or end > len(body) or body[r.start:end] != r.orig:
                return reject()

    # Collect all requested physical writes.
    requests = []
    for i, info in enumerate(parsed):
        wr = fix_ranges[i]["write"]
        requests.append({
            "fix": i,
            "view": info["view"],
            "cell": wr.cell,
            "start": wr.start,
            "end": wr.start + wr.length,
            "text": info["text"],
        })

    # Validate overlap/conflict rules and merge identical requests per cell.
    by_cell = {}
    for req in requests:
        by_cell.setdefault(req["cell"], []).append(req)

    merged_by_cell = {}
    for cell, cell_reqs in by_cell.items():
        ordered = sorted(cell_reqs, key=lambda r: (r["start"], r["end"]))
        merged = []
        for req in ordered:
            if merged:
                last = merged[-1]
                if req["start"] < last["end"]:
                    if (req["start"] == last["start"]
                            and req["end"] == last["end"]
                            and req["text"] == last["text"]):
                        continue
                    return reject()
            merged.append(req)
        merged_by_cell[cell] = merged

    # Shared-cell writes must be requested identically by every current view
    # that uses the cell.
    view_requests = {}
    for req in requests:
        key = (req["cell"], req["start"], req["end"], req["text"])
        view_requests.setdefault(req["view"], set()).add(key)

    for cell, merged in merged_by_cell.items():
        for w in merged:
            key = (cell, w["start"], w["end"], w["text"])
            for name, cells in current["views"].items():
                if cell in cells and key not in view_requests.get(name, ()):
                    return reject()

    # Translate each merged write to raw Markdown coordinates.
    edits = []
    for cell, merged in merged_by_cell.items():
        if cell not in current["cells"]:
            return reject()
        for w in merged:
            file, p = wb.locate(current, cell, w["start"])
            _, q = wb.locate(current, cell, w["end"])
            if p[0] != q[0]:
                return reject()
            edits.append({
                "file": file,
                "start": p,
                "end": q,
                "text": w["text"],
            })

    # Stable right-to-left order within each file (the host also validates the
    # whole batch against one snapshot).
    edits.sort(key=lambda e: (e["file"], -e["start"][0], -e["start"][1]))
    return {"kind": "submit", "version": version, "edits": edits}


def handle(message):
    global _session
    kind = message.get("kind")
    if kind == "start":
        _session = {
            "base": message["base"],
            "fixes": message["fixes"],
            "events": list(message.get("events", [])),
        }
    elif kind == "stale":
        if _session is None:
            return {"kind": "reject", "version": 0}
        _session["events"].extend(message.get("events", []))
    else:
        if _session is None:
            return {"kind": "reject", "version": 0}
        return {"kind": "reject", "version": len(_session["events"])}

    return _evaluate(_session["base"], _session["events"], _session["fixes"])
