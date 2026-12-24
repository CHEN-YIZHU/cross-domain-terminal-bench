"""Safe quick-fix proposal plugin for Inkbook.

The public callback is ``handle(message)``.  The host starts one process per
batch, sends a ``start`` message and may later send one ``stale`` message with
additional user events after rejecting an otherwise valid proposal.
"""

from copy import deepcopy
from bisect import bisect_left

import workbench as wb


# Per-process batch memory.  A fresh interpreter is used for each batch.
_batch = None


def _valid_span_pair(span):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span
    if isinstance(a, bool) or isinstance(b, bool):
        return None
    if not isinstance(a, int) or not isinstance(b, int):
        return None
    return a, b


def _utf8_prefix(s):
    """prefix[i] is the UTF-8 byte length of s[:i]."""
    pref = [0] * (len(s) + 1)
    total = 0
    for i, ch in enumerate(s):
        o = ord(ch)
        if o < 0x80:
            total += 1
        elif o < 0x800:
            total += 2
        elif o < 0x10000:
            total += 3
        else:
            total += 4
        pref[i + 1] = total
    return pref


class _BaseInfo:
    def __init__(self, base):
        self.base = base
        self.prefix_cache = {}
        self.byte_len_cache = {}
        self.layout_cache = {}

    def prefix(self, cell_id):
        pref = self.prefix_cache.get(cell_id)
        if pref is None:
            body = self.base["cells"][cell_id]["body"]
            pref = _utf8_prefix(body)
            self.prefix_cache[cell_id] = pref
        return pref

    def byte_len(self, cell_id):
        n = self.byte_len_cache.get(cell_id)
        if n is None:
            body = self.base["cells"][cell_id]["body"]
            n = len(body.encode("utf-8"))
            self.byte_len_cache[cell_id] = n
        return n

    def layout(self, view):
        """Return (segments, total_bytes) or None when the view is absent.

        Each segment is (cell_id, body_start_byte, body_end_byte) in the
        UTF-8 encoding of workbench.virtual(base, view).
        """
        if view in self.layout_cache:
            return self.layout_cache[view]
        cells = self.base.get("views", {}).get(view)
        if cells is None:
            self.layout_cache[view] = None
            return None
        segs = []
        pos = 0
        for cid in cells:
            header_bytes = len(("-- " + cid + "\n").encode("utf-8"))
            body_start = pos + header_bytes
            body_end = body_start + self.byte_len(cid)
            segs.append((cid, body_start, body_end))
            # trailing newline separator is one ASCII byte
            pos = body_end + 1
        result = (segs, pos)
        self.layout_cache[view] = result
        return result

    def map_span(self, view, a, b):
        """Map a UTF-8 byte span in the base view text to (cell, s, e).

        Returns None if the span is empty, outside one cell body, crosses a
        newline, or is not on UTF-8 character boundaries.
        """
        if a is None or b is None or a >= b:
            return None
        layout = self.layout(view)
        if layout is None:
            return None
        segs, total = layout
        if a < 0 or b > total:
            return None
        for cid, body_start, body_end in segs:
            if body_start <= a and b <= body_end:
                body = self.base["cells"][cid]["body"]
                pref = self.prefix(cid)
                rel_a = a - body_start
                rel_b = b - body_start
                ia = bisect_left(pref, rel_a)
                ib = bisect_left(pref, rel_b)
                if ia >= len(pref) or pref[ia] != rel_a:
                    return None
                if ib >= len(pref) or pref[ib] != rel_b:
                    return None
                if ia >= ib:
                    return None
                target = body[ia:ib]
                if "\n" in target or "\r" in target:
                    return None
                return cid, ia, ib
        return None


class _Span:
    __slots__ = ("cell", "os", "oe", "cs", "ce", "alive", "fix_index")

    def __init__(self, cell, os_, oe_, fix_index):
        self.cell = cell
        self.os = os_
        self.oe = oe_
        self.cs = os_
        self.ce = oe_
        self.alive = True
        self.fix_index = fix_index


def _evaluate(base, fixes, events):
    """Replay all events and return a protocol reply dict."""
    version = len(events)
    reject = {"kind": "reject", "version": version}

    if not isinstance(fixes, list):
        return reject

    info = _BaseInfo(base)
    fix_records = []

    # ------------------------------------------------------------------
    # Validate every fix and its spans against the base lint text.
    # ------------------------------------------------------------------
    for idx, fix in enumerate(fixes):
        if not isinstance(fix, dict):
            return reject
        view = fix.get("view")
        if not isinstance(view, str) or view not in base.get("views", {}):
            return reject

        text = fix.get("text")
        if not isinstance(text, str) or text == "":
            return reject
        if "\n" in text or "\r" in text:
            return reject

        write_pair = _valid_span_pair(fix.get("write"))
        if write_pair is None:
            return reject
        reads = fix.get("reads")
        if not isinstance(reads, list):
            return reject

        mapped_write = info.map_span(view, write_pair[0], write_pair[1])
        if mapped_write is None:
            return reject
        wcell, ws, we = mapped_write
        target = base["cells"][wcell]["body"][ws:we]
        if text == target:
            return reject

        required = {wcell}
        write_span = _Span(wcell, ws, we, idx)
        spans = [write_span]
        for rspan in reads:
            pair = _valid_span_pair(rspan)
            if pair is None:
                return reject
            mapped_read = info.map_span(view, pair[0], pair[1])
            if mapped_read is None:
                return reject
            rcell, rs, re = mapped_read
            required.add(rcell)
            spans.append(_Span(rcell, rs, re, idx))

        fix_records.append(
            {
                "view": view,
                "text": text,
                "write": write_span,
                "spans": spans,
                "required": required,
                "present": set(required),
                "expired": False,
            }
        )

    # Index protected spans by physical cell for fast event updates.
    spans_by_cell = {}
    for fr in fix_records:
        for sp in fr["spans"]:
            spans_by_cell.setdefault(sp.cell, []).append(sp)

    # ------------------------------------------------------------------
    # Replay events while tracking protected spans and view membership.
    # ------------------------------------------------------------------
    state = deepcopy(base)
    try:
        for event in events:
            op = event.get("op")

            if op == "splice":
                cell_id = event.get("cell")
                cell = state.get("cells", {}).get(cell_id)
                if cell is None:
                    return reject
                body_before = cell["body"]
                a = wb.offset(body_before, event["start"])
                b = wb.offset(body_before, event["end"])
                if a < 0 or b < a or b > len(body_before):
                    return reject
                inserted_len = len(event["text"])
                wb.apply(state, event)

                for sp in spans_by_cell.get(cell_id, ()):
                    if not sp.alive:
                        continue
                    s, e = sp.cs, sp.ce
                    if a < b:
                        if a < e and b > s:
                            # deletion / overwrite touching protected chars
                            sp.alive = False
                            fix_records[sp.fix_index]["expired"] = True
                        elif b <= s:
                            delta = inserted_len - (b - a)
                            sp.cs += delta
                            sp.ce += delta
                        # else the replacement is wholly to the right: no shift
                    else:
                        if s < a < e:
                            # insertion strictly inside the protected text
                            if inserted_len > 0:
                                sp.alive = False
                                fix_records[sp.fix_index]["expired"] = True
                        elif a <= s:
                            sp.cs += inserted_len
                            sp.ce += inserted_len
                        # else insertion at or after the right boundary

            elif op == "drop":
                cell_id = event.get("cell")
                if cell_id not in state.get("cells", {}):
                    return reject
                wb.apply(state, event)

                for sp in spans_by_cell.get(cell_id, ()):
                    if sp.alive:
                        sp.alive = False
                        fix_records[sp.fix_index]["expired"] = True
                for fr in fix_records:
                    if cell_id in fr["present"]:
                        fr["present"].discard(cell_id)
                        fr["expired"] = True

            elif op == "view":
                wb.apply(state, event)
                view_name = event.get("view")
                cells_now = state.get("views", {}).get(view_name)
                cells_set = set(cells_now) if cells_now is not None else set()
                for fr in fix_records:
                    if fr["view"] == view_name:
                        if fr["present"] - cells_set:
                            fr["expired"] = True
                        fr["present"] &= cells_set

            elif op in ("move", "style"):
                wb.apply(state, event)

            else:
                return reject
    except Exception:
        return reject

    # Any expired diagnostic or destroyed protected span cancels the batch.
    for fr in fix_records:
        if fr["expired"]:
            return reject
        for sp in fr["spans"]:
            if not sp.alive:
                return reject
        cells_end = state.get("views", {}).get(fr["view"])
        if cells_end is None:
            return reject
        cells_end_set = set(cells_end)
        if not fr["required"].issubset(cells_end_set):
            return reject

    # ------------------------------------------------------------------
    # Build write requests and detect conflicts.
    # ------------------------------------------------------------------
    write_entries = []
    for fr in fix_records:
        ws = fr["write"]
        if not ws.alive:
            return reject
        write_entries.append(
            {
                "cell": ws.cell,
                "os": ws.os,
                "oe": ws.oe,
                "cs": ws.cs,
                "ce": ws.ce,
                "text": fr["text"],
                "view": fr["view"],
            }
        )

    by_cell = {}
    for w in write_entries:
        by_cell.setdefault(w["cell"], []).append(w)

    for entries in by_cell.values():
        n = len(entries)
        for i in range(n):
            wi = entries[i]
            for j in range(i + 1, n):
                wj = entries[j]
                if wi["os"] < wj["oe"] and wj["os"] < wi["oe"]:
                    identical = (
                        wi["os"] == wj["os"]
                        and wi["oe"] == wj["oe"]
                        and wi["text"] == wj["text"]
                    )
                    if not identical:
                        return reject

    # Merge identical requests (including duplicates).
    requests = {}
    for w in write_entries:
        key = (w["cell"], w["os"], w["oe"], w["text"])
        if key not in requests:
            requests[key] = w

    # ------------------------------------------------------------------
    # Every active view using a written cell must request that exact write.
    # ------------------------------------------------------------------
    views_using_cell = {}
    for view_name, cell_list in state.get("views", {}).items():
        for cid in cell_list:
            views_using_cell.setdefault(cid, set()).add(view_name)

    requested_by_view = {}
    for w in write_entries:
        key = (w["cell"], w["os"], w["oe"], w["text"])
        requested_by_view.setdefault(w["view"], set()).add(key)

    for key in requests:
        cell_id = key[0]
        for view_name in views_using_cell.get(cell_id, ()):
            if key not in requested_by_view.get(view_name, ()):
                return reject

    # ------------------------------------------------------------------
    # Produce minimal host edits relative to the latest snapshot.
    # ------------------------------------------------------------------
    edits = []
    try:
        for key, w in requests.items():
            cell_id = w["cell"]
            cs = w["cs"]
            ce = w["ce"]
            if not (0 <= cs < ce):
                return reject
            file_name, start = wb.locate(state, cell_id, cs)
            file_name2, end = wb.locate(state, cell_id, ce)
            if file_name != file_name2:
                return reject
            if start[0] != end[0] or start[1] >= end[1]:
                return reject
            edits.append(
                {
                    "file": file_name,
                    "start": [int(start[0]), int(start[1])],
                    "end": [int(end[0]), int(end[1])],
                    "text": w["text"],
                }
            )
    except Exception:
        return reject

    # Emit right-to-left so same-line edits can be applied by position.
    edits.sort(
        key=lambda e: (e["file"], e["start"][0], e["start"][1]),
        reverse=True,
    )

    return {"kind": "submit", "version": version, "edits": edits}


def handle(message):
    """Public callback used by the Inkbook host."""
    global _batch

    if not isinstance(message, dict):
        return {"kind": "reject", "version": 0}

    kind = message.get("kind")

    if kind == "start":
        base = deepcopy(message.get("base"))
        events = list(message.get("events", []))
        fixes = deepcopy(message.get("fixes", []))
        _batch = {"base": base, "fixes": fixes, "events": events}
        return _evaluate(base, fixes, events)

    if kind == "stale":
        extra = list(message.get("events", []))
        if _batch is None:
            # Protocol guarantees a start call first; reject defensively.
            return {"kind": "reject", "version": len(extra)}
        _batch["events"].extend(extra)
        return _evaluate(_batch["base"], _batch["fixes"], _batch["events"])

    return {"kind": "reject", "version": 0}
