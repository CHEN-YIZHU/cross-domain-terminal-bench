"""Inkbook editor protocol handler.

The host owns all writes.  This module only evaluates batches supplied through
``handle`` and returns one JSON-serialisable batch response.
"""

import copy

import workbench


_PENDING = None


class _Segment(object):
    """One cell body's byte layout inside a view's virtual lint text."""

    __slots__ = ("cell", "start_byte", "end_byte", "body", "body_bytes")

    def __init__(self, cell, start_byte, end_byte, body, body_bytes):
        self.cell = cell
        self.start_byte = start_byte
        self.end_byte = end_byte
        self.body = body
        self.body_bytes = body_bytes

    def byte_to_char(self, local):
        if local < 0 or local > len(self.body_bytes):
            return None
        if self.body.isascii():
            return local
        if local == 0:
            return 0
        try:
            prefix = self.body_bytes[:local].decode("utf-8")
        except UnicodeDecodeError:
            return None
        return len(prefix)


class _Region(object):
    __slots__ = ("cell", "start", "end", "original")

    def __init__(self, cell, start, end, original):
        self.cell = cell
        self.start = start
        self.end = end
        self.original = original


class _FixState(object):
    __slots__ = ("index", "view", "text", "revision", "write", "reads",
                 "protected", "required", "failed")

    def __init__(self, index, view, text, revision, write, reads):
        self.index = index
        self.view = view
        self.text = text
        self.revision = revision
        self.write = write
        self.reads = reads
        self.protected = [write] + list(reads)
        self.required = set(region.cell for region in self.protected)
        self.failed = False


def _reject(version):
    return {"kind": "reject", "version": version}


def _submit(version, edits):
    return {"kind": "submit", "version": version, "edits": edits}


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _build_layout(state, view, cache):
    segments = cache.get(view)
    if segments is not None:
        return segments
    segments = []
    offset = 0
    for cell in state["views"][view]:
        item = state["cells"][cell]
        body = item["body"]
        prefix = ("-- " + cell + "\n").encode("utf-8")
        body_bytes = body.encode("utf-8")
        body_start = offset + len(prefix)
        body_end = body_start + len(body_bytes)
        segments.append(_Segment(cell, body_start, body_end, body, body_bytes))
        offset = body_end + 1
    cache[view] = segments
    return segments


def _map_span(segments, span):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise ValueError("bad span")
    first, second = span
    if not (_is_int(first) and _is_int(second)):
        raise ValueError("bad span")
    if first < 0 or second <= first:
        raise ValueError("bad span")
    for segment in segments:
        if segment.start_byte <= first and second <= segment.end_byte:
            local_start = first - segment.start_byte
            local_end = second - segment.start_byte
            char_start = segment.byte_to_char(local_start)
            char_end = segment.byte_to_char(local_end)
            if char_start is None or char_end is None or char_end <= char_start:
                raise ValueError("bad boundaries")
            target = segment.body[char_start:char_end]
            if not target or "\n" in target or "\r" in target:
                raise ValueError("newline crossing")
            return _Region(segment.cell, char_start, char_end, target)
    raise ValueError("span outside body")


def _init_fix(state, index, raw_fix, revision, layout_cache):
    view = raw_fix.get("view")
    if view not in state["views"]:
        raise ValueError("missing view")
    segments = _build_layout(state, view, layout_cache)
    write = _map_span(segments, raw_fix.get("write"))
    text = raw_fix.get("text")
    if not isinstance(text, str) or not text:
        raise ValueError("bad replacement")
    if "\n" in text or "\r" in text:
        raise ValueError("multi-line replacement")
    if text == write.original:
        raise ValueError("unchanged replacement")
    raw_reads = raw_fix.get("reads", [])
    if not isinstance(raw_reads, (list, tuple)):
        raise ValueError("bad reads")
    reads = []
    for raw_read in raw_reads:
        reads.append(_map_span(segments, raw_read))
    return _FixState(index, view, text, revision, write, reads)


def _update_protections(state, event, active):
    op = event.get("op")
    if op == "splice":
        cell = event["cell"]
        body = state["cells"][cell]["body"]
        start = workbench.offset(body, event["start"])
        end = workbench.offset(body, event["end"])
        inserted = event["text"]
        inserted_len = len(inserted)
        delta = inserted_len - (end - start)
        pure_insert = start == end
        empty_insert = pure_insert and inserted_len == 0
        for fix in active:
            if fix.failed:
                continue
            for region in fix.protected:
                if region.cell != cell:
                    continue
                if pure_insert:
                    if empty_insert:
                        continue
                    if start <= region.start:
                        region.start += inserted_len
                        region.end += inserted_len
                    elif start >= region.end:
                        continue
                    else:
                        fix.failed = True
                        break
                else:
                    if end <= region.start:
                        region.start += delta
                        region.end += delta
                    elif start >= region.end:
                        continue
                    else:
                        fix.failed = True
                        break
    elif op == "drop":
        cell = event["cell"]
        for fix in active:
            if fix.failed:
                continue
            for region in fix.protected:
                if region.cell == cell:
                    fix.failed = True
                    break


def _check_view_loss(state, active):
    view_sets = {}
    for name, cells in state["views"].items():
        view_sets[name] = set(cells)
    for fix in active:
        if fix.failed:
            continue
        cells = view_sets.get(fix.view)
        if cells is None:
            fix.failed = True
            continue
        for cell in fix.required:
            if cell not in cells:
                fix.failed = True
                break


def _evaluate(base, events, raw_fixes, start_event_count):
    version = len(events)

    grouped = {}
    for index, raw_fix in enumerate(raw_fixes):
        if not isinstance(raw_fix, dict):
            return _reject(version)
        revision = raw_fix.get("revision", 0)
        if not _is_int(revision) or revision < 0 or revision > start_event_count:
            return _reject(version)
        grouped.setdefault(revision, []).append((index, raw_fix))

    state = copy.deepcopy(base)
    fix_states = [None] * len(raw_fixes)
    active = []

    def initialize(version_number):
        layout_cache = {}
        bucket = grouped.get(version_number)
        if not bucket:
            return True
        for index, raw_fix in bucket:
            try:
                fix = _init_fix(state, index, raw_fix, version_number, layout_cache)
            except (ValueError, KeyError, TypeError):
                return False
            fix_states[index] = fix
            active.append(fix)
        return True

    if not initialize(0):
        return _reject(version)

    for number, event in enumerate(events, start=1):
        op = event.get("op")
        try:
            _update_protections(state, event, active)
            workbench.apply(state, event)
        except (KeyError, ValueError, StopIteration, IndexError):
            return _reject(version)
        if op == "view" or op == "drop":
            _check_view_loss(state, active)
        if not initialize(number):
            return _reject(version)

    for fix in fix_states:
        if fix is None or fix.failed:
            return _reject(version)
        for region in fix.protected:
            item = state["cells"].get(region.cell)
            if item is None:
                return _reject(version)
            body = item["body"]
            if region.start < 0 or region.end > len(body):
                return _reject(version)
            if region.start >= region.end:
                return _reject(version)
            if body[region.start:region.end] != region.original:
                return _reject(version)
        cells = state["views"].get(fix.view)
        if cells is None:
            return _reject(version)
        cell_set = set(cells)
        for cell in fix.required:
            if cell not in cell_set:
                return _reject(version)

    unique_writes = {}
    requested_by_view = {}
    for fix in fix_states:
        write = fix.write
        key = (write.cell, write.start, write.end)
        previous = unique_writes.get(key)
        if previous is not None and previous != fix.text:
            return _reject(version)
        unique_writes[key] = fix.text
        requested_by_view.setdefault(fix.view, set()).add(
            (write.cell, write.start, write.end, fix.text)
        )

    by_cell = {}
    for cell, start, end in unique_writes:
        by_cell.setdefault(cell, []).append((start, end))
    for intervals in by_cell.values():
        intervals.sort()
        count = len(intervals)
        for left_index in range(count):
            left_start, left_end = intervals[left_index]
            for right_index in range(left_index + 1, count):
                right_start, right_end = intervals[right_index]
                if right_start < left_end:
                    return _reject(version)
                break

    view_cell_sets = {}
    for name, cells in state["views"].items():
        view_cell_sets[name] = set(cells)

    for key, text in unique_writes.items():
        cell, start, end = key
        write_tuple = (cell, start, end, text)
        for name, cells in view_cell_sets.items():
            if cell in cells and write_tuple not in requested_by_view.get(name, ()):
                return _reject(version)

    for name, requested in requested_by_view.items():
        cells = view_cell_sets.get(name)
        if cells is None:
            return _reject(version)
        for cell, _start, _end, _text in requested:
            if cell not in cells:
                return _reject(version)

    edits = []
    for (cell, start, end), text in unique_writes.items():
        try:
            file_one, start_pos = workbench.locate(state, cell, start)
            file_two, end_pos = workbench.locate(state, cell, end)
        except (KeyError, IndexError):
            return _reject(version)
        if file_one != file_two:
            return _reject(version)
        if start_pos[0] != end_pos[0]:
            return _reject(version)
        if start_pos[1] >= end_pos[1]:
            return _reject(version)
        edits.append({
            "file": file_one,
            "start": [int(start_pos[0]), int(start_pos[1])],
            "end": [int(end_pos[0]), int(end_pos[1])],
            "text": text,
        })

    edits.sort(key=lambda edit: (
        edit["file"], -edit["start"][0], -edit["start"][1]
    ))
    return _submit(version, edits)


def handle(message):
    global _PENDING
    kind = message.get("kind")
    if kind == "start":
        base = copy.deepcopy(message["base"])
        events = copy.deepcopy(message["events"])
        fixes = copy.deepcopy(message["fixes"])
        _PENDING = {
            "base": base,
            "events": events,
            "fixes": fixes,
            "start_event_count": len(events),
        }
    elif kind == "stale":
        if _PENDING is None:
            return _reject(len(message.get("events", [])))
        _PENDING["events"].extend(copy.deepcopy(message["events"]))
    else:
        if _PENDING is None:
            return _reject(0)
    pending = _PENDING
    return _evaluate(
        pending["base"],
        pending["events"],
        pending["fixes"],
        pending["start_event_count"],
    )
