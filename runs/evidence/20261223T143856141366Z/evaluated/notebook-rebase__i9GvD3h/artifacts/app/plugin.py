"""Safe batch quick-fix plugin for the Inkbook Markdown editor."""

import copy

import workbench as wb


class _Invalid(Exception):
    pass


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _span_pair(span):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise _Invalid()
    a, b = span
    if not (_is_int(a) and _is_int(b)):
        raise _Invalid()
    return a, b


class _Fix:
    __slots__ = (
        "view",
        "write_cell",
        "write_bs",
        "write_be",
        "old_text",
        "text",
        "write_range",
        "ranges",
        "required",
        "dead",
    )

    def __init__(self, view, write_cell, write_bs, write_be, old_text, text,
                 write_range, ranges, required):
        self.view = view
        self.write_cell = write_cell
        self.write_bs = write_bs
        self.write_be = write_be
        self.old_text = old_text
        self.text = text
        self.write_range = write_range
        self.ranges = ranges
        self.required = required
        self.dead = False


def _parse_fixes(base, fixes):
    """Validate spans and map them from base virtual text to cell bodies."""
    if not isinstance(fixes, list):
        raise _Invalid()
    base_views = base.get("views")
    base_cells = base.get("cells")
    if not isinstance(base_views, dict) or not isinstance(base_cells, dict):
        raise _Invalid()

    records = []
    groups = {}
    for fix in fixes:
        if not isinstance(fix, dict):
            raise _Invalid()
        view = fix.get("view")
        try:
            in_base = view in base_views
        except TypeError:
            raise _Invalid()
        if not in_base:
            raise _Invalid()
        text = fix.get("text")
        if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
            raise _Invalid()
        write_span = _span_pair(fix.get("write"))
        reads = fix.get("reads")
        if not isinstance(reads, (list, tuple)):
            raise _Invalid()
        read_spans = [_span_pair(r) for r in reads]
        rec = {
            "view": view,
            "text": text,
            "write_span": write_span,
            "read_spans": read_spans,
            "write": None,
            "reads": None,
        }
        records.append(rec)
        groups.setdefault(view, []).append(rec)

    for view, recs in groups.items():
        vt = wb.virtual(base, view)
        vb = vt.encode("utf-8")
        vb_len = len(vb)

        view_cells = base_views[view]
        if not isinstance(view_cells, list):
            raise _Invalid()

        # Character-coordinate body segments of the base virtual text.
        segments = []
        cursor = 0
        for cell in view_cells:
            cobj = base_cells.get(cell)
            if not isinstance(cobj, dict):
                raise _Invalid()
            body = cobj.get("body")
            if not isinstance(body, str):
                raise _Invalid()
            body_start = cursor + 4 + len(cell)  # "-- " + id + "\n"
            body_end = body_start + len(body)
            segments.append((body_start, body_end, cell, body))
            cursor = body_end + 1  # trailing "\n"
        if cursor != len(vt):
            raise _Invalid()

        # Gather all endpoints so they are converted/validated consistently.
        endpoints = set()
        for rec in recs:
            for a, b in [rec["write_span"]] + rec["read_spans"]:
                if a < 0 or b < 0 or a >= b or b > vb_len:
                    raise _Invalid()
                endpoints.add(a)
                endpoints.add(b)

        if vt.isascii():
            char_of = {off: off for off in endpoints}
        else:
            # Convert endpoint byte offsets to character indices, validating
            # that every endpoint sits on a UTF-8 code point boundary.
            char_of = {}
            prev = 0
            char_pos = 0
            for off in sorted(endpoints):
                try:
                    chunk = vb[prev:off].decode("utf-8")
                except UnicodeDecodeError:
                    raise _Invalid()
                char_pos += len(chunk)
                char_of[off] = char_pos
                prev = off
            try:
                vb[prev:].decode("utf-8")
            except UnicodeDecodeError:
                raise _Invalid()

        def map_span(a, b):
            ca = char_of[a]
            cb = char_of[b]
            for body_start, body_end, cell, body in segments:
                if body_start <= ca and cb <= body_end:
                    bs = ca - body_start
                    be = cb - body_start
                    sub = body[bs:be]
                    if not sub or "\n" in sub or "\r" in sub:
                        raise _Invalid()
                    return cell, bs, be, sub
            raise _Invalid()

        for rec in recs:
            cell, bs, be, sub = map_span(*rec["write_span"])
            if rec["text"] == sub:
                raise _Invalid()
            rec["write"] = (cell, bs, be, sub)
            mapped_reads = []
            for a, b in rec["read_spans"]:
                mapped_reads.append(map_span(a, b))
            rec["reads"] = mapped_reads

    parsed = []
    for rec in records:
        if rec["write"] is None or rec["reads"] is None:
            raise _Invalid()
        wcell, wbs, wbe, old_text = rec["write"]
        write_range = [wcell, wbs, wbe]
        ranges = [write_range]
        seen = {(wcell, wbs, wbe)}
        read_cells = set()
        for rcell, rbs, rbe, _rsub in rec["reads"]:
            key = (rcell, rbs, rbe)
            if key not in seen:
                seen.add(key)
                ranges.append([rcell, rbs, rbe])
            read_cells.add(rcell)
        required = set(read_cells)
        required.add(wcell)
        parsed.append(
            _Fix(
                rec["view"],
                wcell,
                wbs,
                wbe,
                old_text,
                rec["text"],
                write_range,
                ranges,
                required,
            )
        )
    return parsed


def _check_view_membership(current, parsed):
    views = current.get("views") or {}
    cells = current.get("cells") or {}
    for fix in parsed:
        if fix.dead:
            continue
        view_cells = views.get(fix.view)
        if view_cells is None:
            fix.dead = True
            continue
        for req in fix.required:
            if req not in cells or req not in view_cells:
                fix.dead = True
                break


def _replay_and_evaluate(base, events, fixes):
    """Return edits list for a safe batch, or None for an unsafe batch."""
    parsed = _parse_fixes(base, fixes)
    current = copy.deepcopy(base)

    if not isinstance(events, list):
        raise _Invalid()

    for event in events:
        if not isinstance(event, dict):
            raise _Invalid()
        op = event.get("op")
        if op == "splice":
            cell = event["cell"]
            cobj = current["cells"][cell]
            s0 = cobj["body"]
            a = wb.offset(s0, event["start"])
            b = wb.offset(s0, event["end"])
            text = event["text"]
            delta = len(text) - (b - a)
            if not (a == b and text == ""):
                for fix in parsed:
                    if fix.dead:
                        continue
                    for rg in fix.ranges:
                        if rg[0] != cell:
                            continue
                        s = rg[1]
                        e = rg[2]
                        if b <= s:
                            rg[1] = s + delta
                            rg[2] = e + delta
                        elif a >= e:
                            pass
                        else:
                            fix.dead = True
                            break
            wb.apply(current, event)
        elif op == "view":
            wb.apply(current, event)
            _check_view_membership(current, parsed)
        elif op == "drop":
            k = event["cell"]
            wb.apply(current, event)
            for fix in parsed:
                if not fix.dead and k in fix.required:
                    fix.dead = True
            _check_view_membership(current, parsed)
        elif op == "style" or op == "move":
            wb.apply(current, event)
        else:
            raise _Invalid()

    _check_view_membership(current, parsed)
    for fix in parsed:
        if fix.dead:
            return None

    # Verify the tracked write characters are the original protected ones.
    for fix in parsed:
        cobj = current["cells"].get(fix.write_cell)
        if cobj is None:
            return None
        body = cobj["body"]
        cs = fix.write_range[1]
        ce = fix.write_range[2]
        if cs < 0 or ce > len(body) or body[cs:ce] != fix.old_text:
            return None

    # Merge identical writes, reject conflicts/overlaps, and collect requests.
    merged = {}   # cell -> {(bs, be): {"text": text, "cs": cs, "ce": ce}}
    requests = {} # view -> cell -> set((bs, be, text))
    for fix in parsed:
        cell = fix.write_cell
        span = (fix.write_bs, fix.write_be)
        text = fix.text
        cs = fix.write_range[1]
        ce = fix.write_range[2]
        cellmap = merged.setdefault(cell, {})
        existing = cellmap.get(span)
        if existing is not None:
            if existing["text"] != text:
                return None
            if existing["cs"] != cs or existing["ce"] != ce:
                return None
        else:
            cellmap[span] = {"text": text, "cs": cs, "ce": ce}
        vmap = requests.setdefault(fix.view, {})
        vmap.setdefault(cell, set()).add((span[0], span[1], text))

    for cell, cellmap in merged.items():
        prev_end = -1
        for bs, be in sorted(cellmap.keys()):
            if bs < prev_end:
                return None
            prev_end = be

    # Every active view must request exactly the writes applied to each cell
    # that participates in that view.
    applied = {}
    for cell, cellmap in merged.items():
        applied[cell] = {
            (bs, be, info["text"]) for (bs, be), info in cellmap.items()
        }

    current_views = current.get("views") or {}
    empty = frozenset()
    for view_name, cell_list in current_views.items():
        view_reqs = requests.get(view_name, {})
        for cell in cell_list:
            req = view_reqs.get(cell, empty)
            app = applied.get(cell, empty)
            if req != app:
                return None

    # Produce one raw Markdown edit exactly per merged source target.
    edits = []
    for cell, cellmap in merged.items():
        for (bs, be), info in cellmap.items():
            cs = info["cs"]
            ce = info["ce"]
            file, start = wb.locate(current, cell, cs)
            file2, end = wb.locate(current, cell, ce)
            if file2 != file:
                return None
            if start[0] != end[0]:
                return None
            if start[1] >= end[1]:
                return None
            edits.append(
                {
                    "file": file,
                    "start": [int(start[0]), int(start[1])],
                    "end": [int(end[0]), int(end[1])],
                    "text": info["text"],
                }
            )

    edits.sort(key=lambda e: (e["file"], -e["start"][0], -e["start"][1]))
    return edits


_CTX = None
_LAST_VERSION = 0


def _version_of(events):
    return len(events) if isinstance(events, list) else 0


def handle(message):
    global _CTX, _LAST_VERSION

    if not isinstance(message, dict):
        return {"kind": "reject", "version": _LAST_VERSION}

    kind = message.get("kind")
    if kind == "start":
        base = message.get("base")
        events = message.get("events", [])
        fixes = message.get("fixes", [])
        version = _version_of(events)
        _LAST_VERSION = version
        _CTX = None
        try:
            edits = _replay_and_evaluate(base, events, fixes)
        except Exception:
            edits = None
        if edits is None:
            return {"kind": "reject", "version": int(version)}
        _CTX = {
            "base": base,
            "events": list(events),
            "fixes": fixes,
        }
        return {"kind": "submit", "version": int(version), "edits": edits}

    if kind == "stale":
        new_events = message.get("events", [])
        if _CTX is None:
            # Should only happen after a valid proposal; reject conservatively.
            if isinstance(new_events, list):
                _LAST_VERSION = _LAST_VERSION + len(new_events)
            return {"kind": "reject", "version": int(_LAST_VERSION)}
        full_events = list(_CTX["events"]) + list(new_events)
        version = len(full_events)
        _LAST_VERSION = version
        try:
            edits = _replay_and_evaluate(_CTX["base"], full_events, _CTX["fixes"])
        except Exception:
            edits = None
        _CTX["events"] = full_events
        if edits is None:
            return {"kind": "reject", "version": int(version)}
        return {"kind": "submit", "version": int(version), "edits": edits}

    return {"kind": "reject", "version": int(_LAST_VERSION)}
