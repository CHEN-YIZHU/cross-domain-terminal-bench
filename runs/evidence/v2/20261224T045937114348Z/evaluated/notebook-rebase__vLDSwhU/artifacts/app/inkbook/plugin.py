"""Entrypoint used by editor clients.

The host owns all writes.  This module replays every user event, validates the
lints produced at their respective revisions against docs/editor-protocol.md,
and either proposes a complete batch of raw Markdown edits or explicitly
rejects the batch.
"""

import bisect
import copy

import workbench


_pending = None


class _Span(object):
    """A protected (read or write) character range inside one cell body."""

    __slots__ = ("cell", "start", "end")

    def __init__(self, cell, start, end):
        self.cell = cell
        self.start = start
        self.end = end


class _FixState(object):
    __slots__ = ("view", "text", "required", "spans", "write")

    def __init__(self, view, text, required, spans):
        self.view = view
        self.text = text
        self.required = required
        self.spans = spans
        self.write = spans[0]


def _utf8_offsets(body_bytes):
    """Byte offset of every character boundary in a UTF-8 byte string."""
    offsets = [0]
    index = 0
    limit = len(body_bytes)
    while index < limit:
        lead = body_bytes[index]
        if lead < 0x80:
            step = 1
        elif lead < 0xE0:
            step = 2
        elif lead < 0xF0:
            step = 3
        else:
            step = 4
        index += step
        if index > limit:
            break
        offsets.append(index)
    return offsets


class _Layout(object):
    """UTF-8 byte layout of one view's virtual lint text at one revision."""

    __slots__ = ("cells", "starts", "char_cache", "offset_cache", "calls")

    def __init__(self, state, view):
        views = state.get("views")
        if not isinstance(views, dict) or view not in views:
            self.cells = None
            self.starts = None
            self.char_cache = None
            self.offset_cache = None
            self.calls = None
            return
        cells = []
        starts = []
        cursor = 0
        for cell_id in views[view]:
            cell = state["cells"].get(cell_id)
            if cell is None:
                self.cells = None
                self.starts = None
                self.char_cache = None
                self.offset_cache = None
                self.calls = None
                return
            body = cell["body"]
            body_bytes = body.encode("utf-8")
            # workbench.virtual(): "-- " + cell_id + "\n" + body + "\n"
            cursor += len(cell_id.encode("utf-8")) + 4
            body_start = cursor
            body_end = body_start + len(body_bytes)
            starts.append(body_start)
            cells.append((cell_id, body, body_bytes, body_start, body_end))
            cursor = body_end + 1
        self.cells = cells
        self.starts = starts
        self.char_cache = {}
        self.offset_cache = {}
        self.calls = {}

    def _char_index(self, cell_id, body, body_bytes, rel):
        """Map a body-relative UTF-8 byte offset to a character index."""
        if rel == 0:
            return 0
        if body.isascii():
            if rel <= len(body):
                return rel
            return None
        offsets = self.offset_cache.get(cell_id)
        if offsets is None:
            cache = self.char_cache.get(cell_id)
            if cache is None:
                cache = {}
                self.char_cache[cell_id] = cache
                self.calls[cell_id] = 0
            value = cache.get(rel)
            if value is not None:
                return value
            count = self.calls[cell_id] + 1
            self.calls[cell_id] = count
            if count < 24:
                try:
                    value = len(body_bytes[:rel].decode("utf-8"))
                except UnicodeDecodeError:
                    return None
                cache[rel] = value
                return value
            offsets = _utf8_offsets(body_bytes)
            self.offset_cache[cell_id] = offsets
        index = bisect.bisect_left(offsets, rel)
        if index < len(offsets) and offsets[index] == rel:
            return index
        return None

    def map(self, span):
        """Map a virtual-text UTF-8 byte span to a body character span.

        Returns (cell_id, char_start, char_end, text) or None when the span is
        invalid: outside a body (wrapper or separator), crossing a newline, or
        splitting a character.
        """
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            return None
        a, b = span[0], span[1]
        if not _is_int(a) or not _is_int(b):
            return None
        if a < 0 or b <= a:
            return None
        index = bisect.bisect_right(self.starts, a) - 1
        if index < 0:
            return None
        cell_id, body, body_bytes, body_start, body_end = self.cells[index]
        if b > body_end:
            # Crosses out of the cell body (wrapper, newline, or next cell).
            return None
        rel_a = a - body_start
        rel_b = b - body_start
        char_a = self._char_index(cell_id, body, body_bytes, rel_a)
        if char_a is None:
            return None
        try:
            text = body_bytes[rel_a:rel_b].decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not text or "\n" in text:
            return None
        char_b = char_a + len(text)
        if char_b > len(body) or body[char_a:char_b] != text:
            return None
        return cell_id, char_a, char_b, text


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _reject(version):
    return {"kind": "reject", "version": int(version)}


def _valid_replacement(text):
    if not isinstance(text, str) or text == "":
        return False
    if "\n" in text or "\r" in text:
        return False
    return True


def _init_fix(state, fix, layout_cache, spans_by_cell):
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    try:
        if view not in state["views"]:
            return None
    except TypeError:
        return None
    if view in layout_cache:
        layout = layout_cache[view]
    else:
        layout = _Layout(state, view)
        layout_cache[view] = layout
    if layout.cells is None:
        return None

    write = layout.map(fix.get("write"))
    if write is None:
        return None
    text = fix.get("text")
    if not _valid_replacement(text):
        return None
    if text == write[3]:
        return None

    reads = fix.get("reads", [])
    if not isinstance(reads, (list, tuple)):
        return None

    spans = [_Span(write[0], write[1], write[2])]
    required = {write[0]}
    for read in reads:
        mapped = layout.map(read)
        if mapped is None:
            return None
        spans.append(_Span(mapped[0], mapped[1], mapped[2]))
        required.add(mapped[0])

    for span in spans:
        spans_by_cell.setdefault(span.cell, []).append(span)
    return _FixState(view, text, required, spans)


def _view_intact(state, active):
    """Check the per-view expiry rule after a user event."""
    views = state["views"]
    for fix in active:
        cells = views.get(fix.view)
        if cells is None:
            return False
        cell_set = set(cells)
        for cell_id in fix.required:
            if cell_id not in cell_set:
                # The view lost a required cell; the diagnostic is expired
                # even if the cell returns later.
                return False
    return True


def _apply_event(state, event, spans_by_cell, active):
    """Apply one authoritative user event; False means a diagnostic expired."""
    op = event.get("op")
    if op == "splice":
        cell_id = event["cell"]
        cell = state["cells"].get(cell_id)
        if cell is None:
            return False
        body = cell["body"]
        s = workbench.offset(body, event["start"])
        e = workbench.offset(body, event["end"])
        inserted = event["text"]
        spans = spans_by_cell.get(cell_id)
        if s < e:
            delta = len(inserted) - (e - s)
            if spans:
                for span in spans:
                    a = span.start
                    b = span.end
                    if a < e and s < b:
                        # A protected character is deleted or overwritten,
                        # even if replacement text is identical.
                        return False
                    if e <= a:
                        span.start = a + delta
                        span.end = b + delta
            workbench.apply(state, event)
        elif s == e:
            if inserted:
                count = len(inserted)
                if spans:
                    for span in spans:
                        a = span.start
                        b = span.end
                        if a < s < b:
                            # Insertion strictly inside protected text.
                            return False
                        if s <= a:
                            span.start = a + count
                            span.end = b + count
                workbench.apply(state, event)
        else:
            return False
    else:
        workbench.apply(state, event)

    return _view_intact(state, active)


def _evaluate(base, events, fixes, version, max_revision):
    if not isinstance(fixes, (list, tuple)):
        return _reject(version)

    fixes_by_revision = {}
    for fix in fixes:
        if not isinstance(fix, dict):
            return _reject(version)
        revision = fix.get("revision", 0)
        if not _is_int(revision):
            return _reject(version)
        if revision < 0 or revision > max_revision:
            return _reject(version)
        fixes_by_revision.setdefault(revision, []).append(fix)

    state = copy.deepcopy(base)
    total_events = len(events)
    active = []
    spans_by_cell = {}

    for r in range(total_events + 1):
        due = fixes_by_revision.get(r)
        if due:
            layout_cache = {}
            for fix in due:
                tracked = _init_fix(state, fix, layout_cache, spans_by_cell)
                if tracked is None:
                    return _reject(version)
                active.append(tracked)
        if r == total_events:
            break
        if not _apply_event(state, events[r], spans_by_cell, active):
            return _reject(version)

    # Group rebased writes by physical cell.
    writes_by_cell = {}
    for fix in active:
        write = fix.write
        writes_by_cell.setdefault(write.cell, []).append(
            (write.start, write.end, fix.text, fix.view)
        )

    # Within a cell: identical spans must agree on text, and any nonidentical
    # overlap is rejected even when the replacement text is the same.  Adjacent
    # spans are distinct targets.
    unique_writes = {}
    for cell_id, entries in writes_by_cell.items():
        count = len(entries)
        for i in range(count):
            s1, e1, t1, _v1 = entries[i]
            for j in range(i + 1, count):
                s2, e2, t2, _v2 = entries[j]
                if s1 == s2 and e1 == e2:
                    if t1 != t2:
                        return _reject(version)
                elif s1 < e2 and s2 < e1:
                    return _reject(version)
        cell_unique = unique_writes.setdefault(cell_id, {})
        for s, e, text, view in entries:
            key = (s, e, text)
            requesters = cell_unique.get(key)
            if requesters is None:
                requesters = set()
                cell_unique[key] = requesters
            requesters.add(view)

    # A write into shared text requires every current view using that cell to
    # request that exact rebased source span and replacement.  This also makes
    # every active view see exactly its own requested writes and no others.
    views_using_cell = {}
    for view, cells in state["views"].items():
        for cell_id in cells:
            views_using_cell.setdefault(cell_id, set()).add(view)

    for cell_id, cell_unique in unique_writes.items():
        using = views_using_cell.get(cell_id, set())
        for requesters in cell_unique.values():
            if not using.issubset(requesters):
                return _reject(version)

    # Build minimal raw Markdown host edits; identical writes merge.
    edits = []
    for cell_id, cell_unique in unique_writes.items():
        cell = state["cells"].get(cell_id)
        if cell is None:
            return _reject(version)
        body = cell["body"]
        for (s, e, text) in cell_unique:
            if not (0 <= s < e <= len(body)):
                return _reject(version)
            target = body[s:e]
            if target == text or "\n" in target or "\r" in target:
                return _reject(version)
            try:
                file1, pos1 = workbench.locate(state, cell_id, s)
                file2, pos2 = workbench.locate(state, cell_id, e)
            except Exception:
                return _reject(version)
            if file1 != file2 or pos1[0] != pos2[0]:
                return _reject(version)
            edits.append(
                {
                    "file": file1,
                    "start": [int(pos1[0]), int(pos1[1])],
                    "end": [int(pos2[0]), int(pos2[1])],
                    "text": text,
                }
            )

    if not edits:
        return _reject(version)

    edits.sort(
        key=lambda edit: (
            edit["file"],
            edit["start"][0],
            edit["start"][1],
            edit["end"][0],
            edit["end"][1],
            edit["text"],
        )
    )
    return {"kind": "submit", "version": int(version), "edits": edits}


def handle(message):
    global _pending
    kind = message.get("kind") if isinstance(message, dict) else None
    if kind == "start":
        events = list(message.get("events", []))
        _pending = {
            "base": message["base"],
            "events": events,
            "fixes": message.get("fixes", []),
            "start_events": len(events),
        }
    elif kind == "stale":
        extra = list(message.get("events", [])) if isinstance(message, dict) else []
        if _pending is None:
            return _reject(len(extra))
        _pending["events"] = _pending["events"] + extra
    else:
        return _reject(len(_pending["events"]) if _pending else 0)

    events = _pending["events"]
    version = len(events)
    try:
        return _evaluate(
            _pending["base"],
            events,
            _pending["fixes"],
            version,
            _pending["start_events"],
        )
    except Exception:
        # Any malformed or unevaluable batch must not change user work.
        return _reject(version)
