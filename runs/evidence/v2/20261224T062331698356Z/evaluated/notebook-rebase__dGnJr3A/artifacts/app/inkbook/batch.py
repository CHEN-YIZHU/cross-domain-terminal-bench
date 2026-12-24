"""Evaluation of one editor batch against the Inkbook safety policy.

The host owns every write.  This module only decides whether a batch of lint
fixes may be turned into a proposal of host edits, and which edits those are.
"""

from copy import deepcopy

from . import engine


def _int(value):
    """True for genuine integers (booleans and floats excluded)."""
    return type(value) is int


def build_states(base, events):
    """``states[i]`` is the document after exactly the first ``i`` events."""
    states = [deepcopy(base)]
    for event in events:
        nxt = deepcopy(states[-1])
        engine.apply(nxt, event)
        states.append(nxt)
    return states


def resolve_span(state, view, span):
    """Map a UTF-8 byte span of a view's lint text onto a cell body span.

    Returns ``(cell, start, end)`` with code point offsets inside the cell
    body, or ``None`` when the span is not a nonempty run of whole characters
    on a single body line (wrapper text, newline crossings, split characters,
    empty spans, out of range, ...).
    """
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    low, high = span[0], span[1]
    if not _int(low) or not _int(high):
        return None
    if low < 0 or high <= low:
        return None
    views = state["views"]
    if view not in views:
        return None
    cursor = 0
    for key in views[view]:
        if key not in state["cells"]:
            return None
        body = state["cells"][key]["body"]
        raw = body.encode("utf-8")
        head = cursor + len(("-- " + key + "\n").encode("utf-8"))
        tail = head + len(raw)
        if head <= low and high <= tail:
            try:
                start = len(raw[: low - head].decode("utf-8"))
                end = len(raw[: high - head].decode("utf-8"))
            except UnicodeDecodeError:
                return None
            if start >= end or "\n" in body[start:end]:
                return None
            return key, start, end
        cursor = tail + 1
    return None


def _collect(fixes, states, limit):
    """Resolve every fix at its own revision.

    Returns a list of plans, or ``None`` when a fix is malformed or one of its
    spans is invalid.
    """
    plans = []
    for fix in fixes:
        if not isinstance(fix, dict):
            return None
        revision = fix.get("revision", 0)
        if not _int(revision) or revision < 0 or revision > limit:
            return None
        if revision >= len(states):
            return None
        view = fix.get("view")
        if not isinstance(view, str):
            return None
        state = states[revision]
        if view not in state["views"]:
            return None
        write = resolve_span(state, view, fix.get("write"))
        if write is None:
            return None
        text = fix.get("text")
        if not isinstance(text, str) or not text:
            return None
        if "\n" in text or "\r" in text:
            return None
        body = state["cells"][write[0]]["body"]
        if body[write[1] : write[2]] == text:
            return None
        reads = fix.get("reads", [])
        if not isinstance(reads, list):
            return None
        protected = [write]
        for read in reads:
            resolved = resolve_span(state, view, read)
            if resolved is None:
                return None
            protected.append(resolved)
        plans.append(
            {
                "revision": revision,
                "view": view,
                "spans": [[key, start, end] for key, start, end in protected],
                "text": text,
                "required": set(item[0] for item in protected),
                "expired": False,
            }
        )
    return plans


def _splice_range(state, event):
    """The affected code point range of a splice, or ``None`` for a no-op."""
    if event["op"] != "splice":
        return None
    key = event["cell"]
    if key not in state["cells"]:
        return None
    body = state["cells"][key]["body"]
    low = engine.offset(body, event["start"])
    high = engine.offset(body, event["end"])
    if low > high:
        return None
    if low == high and not event["text"]:
        return None
    return low, high


def _track(events, states, plans):
    """Follow each protected span through every user event after its revision."""
    for index, event in enumerate(events):
        affected = _splice_range(states[index], event)
        if affected is not None:
            low, high = affected
            shift = len(event["text"]) - (high - low)
            key = event["cell"]
            for plan in plans:
                if plan["expired"] or plan["revision"] > index:
                    continue
                for span in plan["spans"]:
                    if span[0] != key:
                        continue
                    start, end = span[1], span[2]
                    if high <= start:
                        span[1] = start + shift
                        span[2] = end + shift
                    elif low >= end:
                        continue
                    else:
                        plan["expired"] = True
                        break
        nxt = states[index + 1]["views"]
        for plan in plans:
            if plan["expired"] or plan["revision"] > index:
                continue
            cells = nxt.get(plan["view"])
            if cells is None or not plan["required"].issubset(cells):
                plan["expired"] = True


def _sane(plans, final):
    """The rebased spans must still fit inside their surviving cells."""
    for plan in plans:
        for key, start, end in plan["spans"]:
            if key not in final["cells"]:
                return False
            if start < 0 or end > len(final["cells"][key]["body"]):
                return False
    return True


def _writes(plans):
    """Group rebased writes, rejecting conflicting or partially overlapping ones.

    Returns ``{(cell, start, end, text): {views}}`` or ``None`` on a conflict.
    """
    grouped = {}
    for plan in plans:
        key, start, end = plan["spans"][0]
        grouped.setdefault(key, []).append((start, end, plan["text"], plan["view"]))
    unique = {}
    for key, entries in grouped.items():
        entries.sort()
        index = 0
        count = len(entries)
        while index < count:
            start, end, text, view = entries[index]
            owners = set([view])
            index += 1
            while index < count and entries[index][0] < end:
                other = entries[index]
                if other[0] != start or other[1] != end or other[2] != text:
                    return None
                owners.add(other[3])
                index += 1
            unique[(key, start, end, text)] = owners
    return unique


def _permitted(unique, final):
    """Every active view using a written cell must request that exact write."""
    for key, owners in unique.items():
        cell = key[0]
        for name, cells in final["views"].items():
            if cell in cells and name not in owners:
                return False
    return True


def _edits(unique, final):
    edits = []
    for key, start, end, text in unique:
        name, point = engine.locate(final, key, start)
        _, finish = engine.locate(final, key, end)
        edits.append({"file": name, "start": point, "end": finish, "text": text})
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
    return edits


def evaluate(base, events, fixes, limit=None):
    """Return the protocol reply for one batch."""
    version = len(events)
    reject = {"kind": "reject", "version": version}
    if limit is None:
        limit = version
    if not isinstance(fixes, list) or not fixes:
        return reject
    try:
        states = build_states(base, events)
        plans = _collect(fixes, states, limit)
        if plans is None:
            return reject
        _track(events, states, plans)
        for plan in plans:
            if plan["expired"]:
                return reject
        final = states[-1]
        if not _sane(plans, final):
            return reject
        unique = _writes(plans)
        if unique is None:
            return reject
        if not _permitted(unique, final):
            return reject
        edits = _edits(unique, final)
    except Exception:
        return reject
    return {"kind": "submit", "version": version, "edits": edits}
