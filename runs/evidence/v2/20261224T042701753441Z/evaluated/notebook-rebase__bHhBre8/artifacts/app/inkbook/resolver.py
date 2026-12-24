"""Batch validation: rebase every diagnostic, then decide safe or unsafe."""

import workbench

from . import state as geo


def analyze(base, events, fixes, horizon):
    """Return the host edits of a safe batch, or ``None`` when unsafe.

    ``horizon`` is the number of events the batch opened with, which bounds
    the revision a diagnostic may claim to have inspected.
    """

    steps, entries, final = _history(base, events, fixes, horizon)
    if steps is None:
        return None

    records = []
    for entry in entries:
        record = _rebase(steps, final, entry)
        if record is None:
            return None
        records.append(record)

    writes = _merge(records)
    if writes is None:
        return None
    if _conflicts(writes):
        return None
    if not _agreement(final, records, writes):
        return None

    edits = _edits(final, writes)
    if edits is None:
        return None
    if not _verify(final, writes, edits):
        return None
    return edits


def _history(base, events, fixes, horizon):
    """Replay a batch once, keeping the states diagnostics ask about."""

    if not isinstance(fixes, list):
        return None, None, None

    revisions = []
    for fix in fixes:
        if not isinstance(fix, dict):
            return None, None, None
        revision = fix.get("revision", 0)
        if not geo.is_int(revision):
            return None, None, None
        if revision < 0 or revision > horizon or revision > len(events):
            return None, None, None
        revisions.append(revision)

    needed = set(revisions)
    working = geo.snapshot(base)
    seen = {}
    if 0 in needed:
        seen[0] = geo.snapshot(working)

    steps = []
    for index, event in enumerate(events):
        steps.append(geo.effect(working, event))
        workbench.apply(working, event)
        if index + 1 in needed:
            seen[index + 1] = geo.snapshot(working)

    entries = [
        {"fix": fix, "revision": revision, "state": seen.get(revision)}
        for fix, revision in zip(fixes, revisions)
    ]
    return steps, entries, working


def _span(state, view, raw):
    """Resolve one lint-text byte span to a protected body span, or ``None``."""

    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    first, last = raw
    if not geo.is_int(first) or not geo.is_int(last):
        return None
    if first < 0 or last <= first:
        return None
    segment = geo.segment_at(state, view, first)
    if segment is None:
        return None
    cell, seg_start, seg_end = segment
    if last > seg_end:
        return None
    body = state["cells"][cell]["body"]
    low = geo.char_at_byte(body, first - seg_start)
    high = geo.char_at_byte(body, last - seg_start)
    if low is None or high is None:
        return None
    token = geo.token_of(body, low, high)
    if token is None:
        return None
    return {"cell": cell, "low": low, "high": high, "token": token}


def _shift(span, step):
    """Move a protected span across one user event, or ``None`` if it broke."""

    cell = span["cell"]
    low = span["low"]
    high = span["high"]
    op = step["op"]
    if op == "splice":
        if step["cell"] != cell:
            return span
        start = step["start"]
        end = step["end"]
        inserted = step["inserted"]
        if start == end and inserted == 0:
            return span  # an empty splice changes nothing
        if end <= low:
            delta = inserted - (end - start)
            return {"cell": cell, "low": low + delta, "high": high + delta,
                    "token": span["token"]}
        if start >= high:
            return span
        return None
    if op == "drop" and step["cell"] == cell:
        return None
    return span


def _token(state, span):
    """Current text of a protected span, or ``None`` when it is gone."""

    cell = state["cells"].get(span["cell"])
    if cell is None:
        return None
    return geo.token_of(cell["body"], span["low"], span["high"])


def _rebase(steps, final, entry):
    """Validate one diagnostic and rebase its protected spans onto latest."""

    fix = entry["fix"]
    revision = entry["revision"]
    origin = entry["state"]
    if origin is None:
        return None
    view = fix.get("view")
    if not isinstance(view, str) or view not in origin["views"]:
        return None
    text = fix.get("text")
    if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
        return None

    write = _span(origin, view, fix.get("write"))
    if write is None:
        return None
    raw_reads = fix.get("reads", [])
    if not isinstance(raw_reads, (list, tuple)):
        return None
    reads = []
    for raw in raw_reads:
        span = _span(origin, view, raw)
        if span is None:
            return None
        reads.append(span)
    if write["token"] == text:
        return None

    protected = reads + [write]
    required = {span["cell"] for span in protected}

    for index in range(revision, len(steps)):
        step = steps[index]
        op = step["op"]
        if op == "view":
            if step["view"] == view and not required <= set(step["cells"]):
                return None
        elif op == "drop":
            if step["cell"] in required:
                return None
        moved = []
        for span in protected:
            shifted = _shift(span, step)
            if shifted is None:
                return None
            moved.append(shifted)
        protected = moved

    for span in protected:
        if _token(final, span) != span["token"]:
            return None

    write = protected[-1]
    if write["cell"] not in final["views"].get(view, ()):
        return None
    return {
        "view": view,
        "cell": write["cell"],
        "low": write["low"],
        "high": write["high"],
        "text": text,
    }


def _merge(records):
    """Merge identical physical writes and reject conflicting replacements."""

    keys = set()
    texts = {}
    for record in records:
        key = (record["cell"], record["low"], record["high"])
        keys.add(key)
        seen = texts.get(key)
        if seen is None:
            texts[key] = record["text"]
        elif seen != record["text"]:
            return None
    if not keys:
        return None
    return {key: texts[key] for key in keys}


def _conflicts(writes):
    """True when two physical write spans overlap without being identical."""

    grouped = {}
    for cell, low, high in writes:
        grouped.setdefault(cell, []).append((low, high))
    for spans in grouped.values():
        spans.sort()
        for earlier, later in zip(spans, spans[1:]):
            if later[0] < earlier[1]:
                return True
    return False


def _agreement(final, records, writes):
    """Every active view must see exactly its own requested writes."""

    applied = {}
    for cell, low, high in writes:
        applied.setdefault(cell, set()).add((low, high))

    own = {}
    for record in records:
        view = record["view"]
        if record["cell"] not in final["views"].get(view, ()):
            return False
        own.setdefault((view, record["cell"]), set()).add(
            (record["low"], record["high"])
        )

    for view, cells in final["views"].items():
        for cell in set(cells):
            if own.get((view, cell), set()) != applied.get(cell, set()):
                return False
    return True


def _edits(final, writes):
    """Translate every physical write into one single line host edit."""

    edits = []
    for (cell, low, high), text in writes.items():
        body = final["cells"][cell]["body"]
        if geo.token_of(body, low, high) is None:
            return None
        try:
            name, start = workbench.locate(final, cell, low)
            _, end = workbench.locate(final, cell, high)
        except (KeyError, IndexError, ValueError):
            return None
        if start[0] != end[0] or start[1] > end[1]:
            return None
        edits.append(dict(file=name, start=list(start), end=list(end), text=text))
    edits.sort(key=lambda item: (item["file"], item["start"], item["end"]))
    return edits


def _verify(final, writes, edits):
    """Apply the edits to the rendered files and compare with the target."""

    expected = geo.bodies_after(final, writes)
    if expected is None:
        return False
    want = workbench.render(expected)
    have = workbench.render(final)

    grouped = {}
    for edit in edits:
        grouped.setdefault(edit["file"], []).append(edit)

    for name, rows in have.items():
        items = grouped.get(name)
        if items:
            patched = _patch(rows, items)
            if patched is None or patched != want.get(name):
                return False
        elif rows != want.get(name):
            return False
    return True


def _patch(text, edits):
    """Apply single line edits from right to left, rejecting overlaps."""

    rows = text.split("\n")
    starts = []
    cursor = 0
    for row in rows:
        starts.append(cursor)
        cursor += len(row) + 1

    located = []
    for edit in edits:
        line_start, col_start = edit["start"]
        line_end, col_end = edit["end"]
        if line_start < 0 or line_end < 0:
            return None
        if line_start >= len(rows) or line_end >= len(rows):
            return None
        try:
            begin = starts[line_start] + workbench.offset(rows[line_start], [0, col_start])
            finish = starts[line_end] + workbench.offset(rows[line_end], [0, col_end])
        except (IndexError, UnicodeDecodeError, ValueError):
            return None
        if begin > finish:
            return None
        located.append((begin, finish, edit["text"]))

    located.sort(reverse=True)
    limit = None
    for begin, finish, replacement in located:
        if limit is not None and finish > limit:
            return None
        text = text[:begin] + replacement + text[finish:]
        limit = begin
    return text
