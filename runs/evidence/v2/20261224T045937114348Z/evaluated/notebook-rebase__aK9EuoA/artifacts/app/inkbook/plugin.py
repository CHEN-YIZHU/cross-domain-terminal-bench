"""Inkbook editor integration.

Clients only ever call :func:`handle`.  A batch is replayed from the
immutable base snapshot together with the ordered event list, each fix is
validated at its own diagnostic revision, its protected reads and write are
tracked through every later event, and only a fully consistent batch is
turned into host edits.  Anything unsafe is rejected explicitly.
"""

import bisect
from copy import deepcopy

import workbench


_pending = None


def handle(message):
    """Handle one protocol message (``start`` or ``stale``)."""
    global _pending
    if not isinstance(message, dict):
        if _pending is None:
            return {"kind": "reject", "version": 0}
        return {"kind": "reject", "version": len(_pending["events"])}

    kind = message.get("kind")
    if kind == "start":
        events = list(message.get("events") or [])
        fixes = message.get("fixes")
        if fixes is None:
            fixes = []
        _pending = {
            "base": deepcopy(message["base"]),
            "events": events,
            # Revisions are defined against the start message's history.
            "revision_limit": len(events),
            "fixes": deepcopy(list(fixes)),
        }
    elif kind == "stale":
        if _pending is None:
            return {"kind": "reject", "version": 0}
        # The same original diagnostics are re-evaluated on the longer history.
        _pending["events"].extend(list(message.get("events") or []))
    else:
        if _pending is None:
            return {"kind": "reject", "version": 0}
        return {"kind": "reject", "version": len(_pending["events"])}

    version = len(_pending["events"])
    try:
        ok, edits = _evaluate(
            _pending["base"],
            _pending["events"],
            _pending["fixes"],
            _pending["revision_limit"],
        )
    except Exception:
        ok, edits = False, None
    if not ok:
        return {"kind": "reject", "version": version}
    return {"kind": "submit", "version": version, "edits": edits}


# ---------------------------------------------------------------------------
# Helpers


def _is_int(value):
    return type(value) is int


def _byte_length(body):
    """Number of UTF-8 bytes of *body*."""
    return len(body.encode("utf-8"))


def _char_offsets(body):
    """UTF-8 byte offset of every code point boundary in *body*."""
    offsets = [0] * (len(body) + 1)
    total = 0
    for i, ch in enumerate(body):
        cp = ord(ch)
        if cp < 0x80:
            total += 1
        elif cp < 0x800:
            total += 2
        elif cp < 0x10000:
            total += 3
        else:
            total += 4
        offsets[i + 1] = total
    return offsets


def _resolve_span(state, byte_len, offsets_cache, view, a, b):
    """Resolve a UTF-8 byte span in a view's lint text to a body span.

    Returns ``{"cell", "char_start", "char_end", "text"}`` or ``None`` when
    the span is not valid protected text (empty, crossing a wrapper or a
    line break, or not on character boundaries).
    """
    if not _is_int(a) or not _is_int(b):
        return None
    if a < 0 or b < 0 or a >= b:
        return None
    cells = state["views"].get(view)
    if cells is None:
        return None
    pos = 0
    for cid in cells:
        cell = state["cells"].get(cid)
        if cell is None:
            return None
        body_start = pos + len(("-- " + cid + "\n").encode("utf-8"))
        body_end = body_start + byte_len[cid]
        if body_start <= a and b <= body_end:
            body = cell["body"]
            cached = offsets_cache.get(cid)
            if cached is None or cached[0] is not body:
                cached = (body, _char_offsets(body))
                offsets_cache[cid] = cached
            offsets = cached[1]
            ba = a - body_start
            bb = b - body_start
            if ba < 0 or bb > offsets[-1] or ba >= bb:
                return None
            char_start = bisect.bisect_left(offsets, ba)
            if char_start > len(body) or offsets[char_start] != ba:
                return None
            char_end = bisect.bisect_left(offsets, bb)
            if char_end > len(body) or offsets[char_end] != bb:
                return None
            text = body[char_start:char_end]
            if "\n" in text or "\r" in text:
                return None
            return {
                "cell": cid,
                "char_start": char_start,
                "char_end": char_end,
                "text": text,
            }
        pos = body_end + 1  # trailing LF after each body
    return None


def _make_record(fix, state, byte_len, offsets_cache, spans, records):
    """Validate a fix at its diagnostic revision and start protecting it."""
    if not isinstance(fix, dict):
        return False
    view = fix.get("view")
    if not isinstance(view, str) or view not in state["views"]:
        return False
    write = fix.get("write")
    if not isinstance(write, (list, tuple)) or len(write) != 2:
        return False
    resolved_write = _resolve_span(state, byte_len, offsets_cache, view, write[0], write[1])
    if resolved_write is None:
        return False
    text = fix.get("text")
    if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
        return False
    reads = fix.get("reads", [])
    if reads is None:
        reads = []
    if not isinstance(reads, list):
        return False
    resolved_reads = []
    for pair in reads:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return False
        resolved = _resolve_span(state, byte_len, offsets_cache, view, pair[0], pair[1])
        if resolved is None:
            return False
        resolved_reads.append(resolved)

    rec = {
        "view": view,
        "text": text,
        "valid": True,
        "write_span": None,
        "read_spans": [],
        "required_cells": set(),
    }
    for role, resolved in [("write", resolved_write)] + [
        ("read", item) for item in resolved_reads
    ]:
        span = {
            "rec": rec,
            "role": role,
            "cell": resolved["cell"],
            "lo": resolved["char_start"],
            "hi": resolved["char_end"],
            "text": resolved["text"],
            "valid": True,
        }
        spans.append(span)
        rec["required_cells"].add(resolved["cell"])
        if role == "write":
            rec["write_span"] = span
        else:
            rec["read_spans"].append(span)
    records.append(rec)
    return True


def _apply_event(state, event, byte_len, offsets_cache, spans, records):
    """Apply one authoritative event and advance protected spans."""
    if not isinstance(event, dict):
        return False
    op = event.get("op")

    if op == "splice":
        cell_id = event.get("cell")
        if cell_id not in state["cells"]:
            return False
        old_body = state["cells"][cell_id]["body"]
        try:
            s0 = workbench.offset(old_body, event["start"])
            s1 = workbench.offset(old_body, event["end"])
        except Exception:
            return False
        if s1 < s0 or s0 < 0 or s1 > len(old_body):
            return False
        new_text = event.get("text")
        if not isinstance(new_text, str):
            return False
        old_len = len(old_body)
        workbench.apply(state, event)
        new_body = state["cells"][cell_id]["body"]
        delta = len(new_body) - old_len
        byte_len[cell_id] += len(new_text.encode("utf-8")) - _byte_length(
            old_body[s0:s1]
        )
        offsets_cache.pop(cell_id, None)
        if s0 < s1:
            # A deletion or a replacement (even with identical text) touches
            # new characters; anything overlapping protected text expires.
            for span in spans:
                if not span["valid"] or span["cell"] != cell_id:
                    continue
                lo = span["lo"]
                hi = span["hi"]
                if s0 < hi and s1 > lo:
                    span["valid"] = False
                    span["rec"]["valid"] = False
                    return False
                if s1 <= lo:
                    span["lo"] = lo + delta
                    span["hi"] = hi + delta
        else:
            if delta != 0 and new_text:
                for span in spans:
                    if not span["valid"] or span["cell"] != cell_id:
                        continue
                    lo = span["lo"]
                    hi = span["hi"]
                    if lo < s0 < hi:
                        # Insertion strictly inside the protected text.
                        span["valid"] = False
                        span["rec"]["valid"] = False
                        return False
                    if s0 <= lo:
                        # Left boundary or earlier: the text shifts right.
                        span["lo"] = lo + delta
                        span["hi"] = hi + delta
        return True

    if op == "view":
        view = event.get("view")
        if not isinstance(view, str):
            return False
        workbench.apply(state, event)
        current = state["views"].get(view)
        present = set(current) if current is not None else set()
        for rec in records:
            if rec["view"] == view:
                for required in rec["required_cells"]:
                    if required not in present:
                        rec["valid"] = False
                        return False
        return True

    if op == "drop":
        dropped = event.get("cell")
        if dropped not in state["cells"]:
            return False
        workbench.apply(state, event)
        byte_len.pop(dropped, None)
        offsets_cache.pop(dropped, None)
        for rec in records:
            if dropped in rec["required_cells"]:
                rec["valid"] = False
                return False
        return True

    if op in ("move", "style"):
        try:
            workbench.apply(state, event)
        except Exception:
            return False
        return True

    return False


def _evaluate(base, events, fixes, revision_limit):
    """Evaluate every fix of the batch against the complete history."""
    if not isinstance(base, dict) or not isinstance(events, list):
        return False, None
    if not isinstance(fixes, list):
        return False, None
    n = len(events)

    by_revision = {}
    for fix in fixes:
        if not isinstance(fix, dict):
            return False, None
        revision = fix.get("revision", 0)
        if not _is_int(revision):
            return False, None
        if revision < 0 or revision > n or revision > revision_limit:
            return False, None
        by_revision.setdefault(revision, []).append(fix)

    state = deepcopy(base)
    byte_len = {}
    for cid, cell in state["cells"].items():
        byte_len[cid] = _byte_length(cell["body"])
    offsets_cache = {}
    spans = []
    records = []

    for revision in range(n + 1):
        group = by_revision.get(revision)
        if group:
            for fix in group:
                if not _make_record(
                    fix, state, byte_len, offsets_cache, spans, records
                ):
                    return False, None
        if revision == n:
            break
        if not _apply_event(
            state, events[revision], byte_len, offsets_cache, spans, records
        ):
            return False, None

    active_views = state["views"]

    # Every protected span must still exist, be contiguous and unchanged.
    for rec in records:
        if not rec["valid"]:
            return False, None
        view = rec["view"]
        if view not in active_views:
            return False, None
        view_cells = set(active_views[view])
        for required in rec["required_cells"]:
            if required not in view_cells:
                return False, None
        for span in [rec["write_span"]] + rec["read_spans"]:
            if span is None or not span["valid"]:
                return False, None
            cell = state["cells"].get(span["cell"])
            if cell is None:
                return False, None
            body = cell["body"]
            lo = span["lo"]
            hi = span["hi"]
            if lo < 0 or hi > len(body) or hi <= lo:
                return False, None
            if body[lo:hi] != span["text"]:
                return False, None

    # Rebased physical write spans (char offsets in the final cell bodies;
    # the bodies are shared, so identical char spans mean identical bytes).
    for rec in records:
        span = rec["write_span"]
        rec["physical"] = (span["cell"], span["lo"], span["hi"], rec["text"])

    # Identical writes merge, conflicting or overlapping writes reject.
    by_cell = {}
    for rec in records:
        cell, lo, hi, text = rec["physical"]
        by_cell.setdefault(cell, []).append((lo, hi, text))

    merged = {}
    for cell, entries in by_cell.items():
        unique = {}
        for lo, hi, text in entries:
            key = (lo, hi)
            if key in unique:
                if unique[key] != text:
                    return False, None
            else:
                unique[key] = text
        ordered = sorted(unique.items(), key=lambda item: item[0])
        for i in range(1, len(ordered)):
            if ordered[i][0][0] < ordered[i - 1][0][1]:
                return False, None
        merged[cell] = [(lo, hi, text) for (lo, hi), text in ordered]

    # Every active view must request exactly the writes it would see.
    requested = {}
    for rec in records:
        requested.setdefault(rec["view"], set()).add(rec["physical"])
    for view, cells in active_views.items():
        affected = set()
        for cell in cells:
            for lo, hi, text in merged.get(cell, []):
                affected.add((cell, lo, hi, text))
        if affected != requested.get(view, set()):
            return False, None

    # Translate the merged writes into raw host edits.
    edits = []
    for cell in merged:
        for lo, hi, text in merged[cell]:
            body = state["cells"][cell]["body"]
            if hi <= lo or lo < 0 or hi > len(body):
                return False, None
            target = body[lo:hi]
            if "\n" in target or "\r" in target:
                return False, None
            try:
                file_one, start = workbench.locate(state, cell, lo)
                file_two, end = workbench.locate(state, cell, hi)
            except Exception:
                return False, None
            if file_one != file_two:
                return False, None
            if start[0] != end[0]:
                return False, None
            if not _is_int(start[1]) or not _is_int(end[1]):
                return False, None
            if not start[1] < end[1]:
                return False, None
            edits.append(
                {
                    "file": file_one,
                    "start": [int(start[0]), int(start[1])],
                    "end": [int(end[0]), int(end[1])],
                    "text": text,
                }
            )

    edits.sort(key=lambda item: (item["file"], item["start"][0], item["start"][1]))
    return True, edits
