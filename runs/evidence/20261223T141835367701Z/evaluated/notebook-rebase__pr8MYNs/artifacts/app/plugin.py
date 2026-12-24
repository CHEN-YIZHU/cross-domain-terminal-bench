"""Safe, identity-tracking repair plugin for the Markdown SQL notebook."""

from copy import deepcopy

import workbench as wb


class _Span:
    __slots__ = ("cell", "base_start", "base_end", "base_text", "cur_start", "cur_end")

    def __init__(self, cell, base_start, base_end, base_text):
        self.cell = cell
        self.base_start = base_start
        self.base_end = base_end
        self.base_text = base_text
        self.cur_start = base_start
        self.cur_end = base_end


class _Fix:
    __slots__ = ("view", "write", "reads", "text", "required", "alive", "all_spans")

    def __init__(self, view, write, reads, text):
        self.view = view
        self.write = write
        self.reads = reads
        self.text = text
        self.required = {write.cell} | {r.cell for r in reads}
        self.alive = True
        self.all_spans = [write] + list(reads)


def _view_info(base, view):
    """Return (utf8_bytes, segments) for a base view, or None if malformed."""
    if not isinstance(view, str):
        return None
    views = base.get("views", {})
    if view not in views:
        return None
    cells = views[view]
    if not isinstance(cells, list):
        return None
    try:
        vtext = wb.virtual(base, view)
    except Exception:
        return None
    if not isinstance(vtext, str):
        return None
    vbytes = vtext.encode("utf-8")
    segments = []
    off = 0
    base_cells = base.get("cells", {})
    for cid in cells:
        if not isinstance(cid, str) or cid not in base_cells:
            return None
        body = base_cells[cid].get("body")
        if not isinstance(body, str):
            return None
        header = "-- " + cid + "\n"
        hb = header.encode("utf-8")
        bb = body.encode("utf-8")
        bstart = off + len(hb)
        bend = bstart + len(bb)
        segments.append((cid, body, bstart, bend))
        off = bend + 1
    if off != len(vbytes):
        return None
    return vbytes, segments


def _parse_span(info, span):
    """Validate a base-lint UTF-8 byte span and map it to a body code point span."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span
    if type(a) is not int or type(b) is not int:
        return None
    vbytes, segments = info
    if not (0 <= a < b <= len(vbytes)):
        return None
    found = None
    for cid, body, bstart, bend in segments:
        if bstart <= a and b <= bend:
            found = (cid, body, bstart)
            break
    if found is None:
        return None
    cid, body, bstart = found
    try:
        target = vbytes[a:b].decode("utf-8")
        prefix = vbytes[bstart:a].decode("utf-8")
    except UnicodeDecodeError:
        return None
    if target == "" or "\n" in target or "\r" in target:
        return None
    cp_start = len(prefix)
    cp_end = cp_start + len(target)
    if body[cp_start:cp_end] != target:
        return None
    return _Span(cid, cp_start, cp_end, target)


def _parse_fixes(base, raw_fixes):
    if not isinstance(raw_fixes, list):
        return None
    infos = {}
    fixes = []
    for raw in raw_fixes:
        if not isinstance(raw, dict):
            return None
        view = raw.get("view")
        if not isinstance(view, str):
            return None
        if view not in infos:
            info = _view_info(base, view)
            if info is None:
                return None
            infos[view] = info
        info = infos[view]
        write = _parse_span(info, raw.get("write"))
        if write is None:
            return None
        raw_reads = raw.get("reads")
        if not isinstance(raw_reads, list):
            return None
        reads = []
        for r in raw_reads:
            sp = _parse_span(info, r)
            if sp is None:
                return None
            reads.append(sp)
        text = raw.get("text")
        if not isinstance(text, str) or text == "":
            return None
        if "\n" in text or "\r" in text:
            return None
        if text == write.base_text:
            return None
        fixes.append(_Fix(view, write, reads, text))
    return fixes


def _apply_splice_to_fix(fx, cell_id, s, e, text):
    """Update all protected spans of fx for a splice event on cell_id.

    Returns False if the event expires the fix.
    """
    if s == e:
        if text == "":
            return True
        for sp in fx.all_spans:
            if sp.cell != cell_id:
                continue
            a = sp.cur_start
            b = sp.cur_end
            if a < s < b:
                return False
            if s <= a:
                sp.cur_start = a + len(text)
                sp.cur_end = b + len(text)
        return True
    for sp in fx.all_spans:
        if sp.cell != cell_id:
            continue
        a = sp.cur_start
        b = sp.cur_end
        if s < b and a < e:
            return False
        if e <= a:
            delta = len(text) - (e - s)
            sp.cur_start = a + delta
            sp.cur_end = b + delta
    return True


def _state_has_required(state, fx):
    cells = state.get("views", {}).get(fx.view)
    if cells is None:
        return False
    for c in fx.required:
        if c not in cells:
            return False
    return True


def _fix_spans_match(state, fx, only_cell=None):
    state_cells = state.get("cells", {})
    for sp in fx.all_spans:
        if only_cell is not None and sp.cell != only_cell:
            continue
        c = state_cells.get(sp.cell)
        if c is None:
            return False
        body = c.get("body")
        if not isinstance(body, str):
            return False
        if sp.cur_start < 0 or sp.cur_end < sp.cur_start or sp.cur_end > len(body):
            return False
        if sp.cur_end - sp.cur_start != len(sp.base_text):
            return False
        if not body.startswith(sp.base_text, sp.cur_start, sp.cur_end):
            return False
    return True


def _reject(version):
    return {"kind": "reject", "version": version}


def _evaluate(base, raw_fixes, events):
    version = len(events)
    fixes = _parse_fixes(base, raw_fixes)
    if fixes is None:
        return _reject(version)

    # Validate initial (version 0) conditions.
    for fx in fixes:
        if not _state_has_required(base, fx) or not _fix_spans_match(base, fx):
            fx.alive = False
    if any(not fx.alive for fx in fixes):
        return _reject(version)

    state = deepcopy(base)
    for event in events:
        try:
            op = event.get("op") if isinstance(event, dict) else None
            if op == "splice":
                cell_id = event["cell"]
                cell = state["cells"].get(cell_id)
                if cell is None:
                    return _reject(version)
                body = cell["body"]
                s = wb.offset(body, event["start"])
                e = wb.offset(body, event["end"])
                text = event["text"]
                if not isinstance(text, str) or s > e:
                    return _reject(version)
                for fx in fixes:
                    if fx.alive and not _apply_splice_to_fix(fx, cell_id, s, e, text):
                        fx.alive = False
                wb.apply(state, event)
                for fx in fixes:
                    if fx.alive and not _fix_spans_match(state, fx, cell_id):
                        fx.alive = False
            else:
                wb.apply(state, event)
                if op in ("view", "drop"):
                    for fx in fixes:
                        if fx.alive and not _state_has_required(state, fx):
                            fx.alive = False
        except Exception:
            return _reject(version)

        for fx in fixes:
            if fx.alive and not _state_has_required(state, fx):
                fx.alive = False
        if any(not fx.alive for fx in fixes):
            return _reject(version)

    # Merge identical write requests and reject conflicts/overlaps.
    write_map = {}  # (cell, base_start, base_end) -> dict(text, cur_start, cur_end)
    for fx in fixes:
        sp = fx.write
        key = (sp.cell, sp.base_start, sp.base_end)
        if key in write_map:
            if write_map[key]["text"] != fx.text:
                return _reject(version)
        else:
            write_map[key] = {
                "text": fx.text,
                "cur_start": sp.cur_start,
                "cur_end": sp.cur_end,
            }

    by_cell = {}
    for cell, bs, be in write_map:
        by_cell.setdefault(cell, []).append((bs, be))
    for intervals in by_cell.values():
        intervals.sort()
        for i in range(1, len(intervals)):
            if intervals[i][0] < intervals[i - 1][1]:
                return _reject(version)

    # Every current view using a written cell must request that exact write.
    view_reqs = {}
    for fx in fixes:
        sp = fx.write
        req = (sp.cell, sp.base_start, sp.base_end, fx.text)
        view_reqs.setdefault(fx.view, set()).add(req)
    for (cell, bs, be), info in write_map.items():
        req = (cell, bs, be, info["text"])
        for view, cells in state.get("views", {}).items():
            if cell in cells:
                if req not in view_reqs.get(view, ()):
                    return _reject(version)

    # Build host edits relative to the current snapshot.
    edits = []
    base_cells = base.get("cells", {})
    state_cells = state.get("cells", {})
    for (cell, bs, be), info in write_map.items():
        p = info["cur_start"]
        q = info["cur_end"]
        body = state_cells[cell]["body"]
        base_body = base_cells[cell]["body"]
        if p < 0 or q < p or q > len(body):
            return _reject(version)
        if not body.startswith(base_body[bs:be], p, q):
            return _reject(version)
        try:
            file_name, start = wb.locate(state, cell, p)
            _, end = wb.locate(state, cell, q)
        except Exception:
            return _reject(version)
        if start[0] != end[0]:
            return _reject(version)
        edits.append({
            "file": file_name,
            "start": start,
            "end": end,
            "text": info["text"],
        })

    edits.sort(key=lambda e: (e["file"], e["start"][0], e["start"][1]))
    return {"kind": "submit", "version": version, "edits": edits}


_session = None


def handle(message):
    global _session
    kind = message.get("kind") if isinstance(message, dict) else None
    if kind == "start":
        base = deepcopy(message["base"])
        raw_fixes = deepcopy(message.get("fixes", []))
        events = deepcopy(list(message.get("events", [])))
        _session = (base, raw_fixes, events)
        try:
            return _evaluate(base, raw_fixes, events)
        except Exception:
            return _reject(len(events))
    if kind == "stale":
        if _session is None:
            ev = message.get("events", [])
            return _reject(len(ev) if isinstance(ev, list) else 0)
        base, raw_fixes, events = _session
        more = message.get("events", [])
        if not isinstance(more, list):
            more = []
        more = deepcopy(more)
        events = events + more
        _session = (base, raw_fixes, events)
        try:
            return _evaluate(base, raw_fixes, events)
        except Exception:
            return _reject(len(events))
    return _reject(0)
