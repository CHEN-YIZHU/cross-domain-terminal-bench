"""Decide whether a whole batch of lint diagnostics may be applied.

The protocol lives in ``docs/editor-protocol.md``.  Every diagnostic is
anchored to the revision it inspected, rebased through the user events that
followed it, and then checked against the batch-wide sharing and conflict
rules before any host edit is produced.
"""

from . import wb
from .history import build
from .spans import Bytes, ViewIndex


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


class _Indexer:
    """Cache one :class:`ViewIndex` per (revision, view)."""

    def __init__(self, snaps):
        self.snaps = snaps
        self.bytes = Bytes()
        self.cache = {}

    def get(self, revision, view):
        key = (revision, view)
        index = self.cache.get(key)
        if index is None:
            index = ViewIndex(self.snaps[revision], view, self.bytes)
            self.cache[key] = index
        return index


def _advance(region, cell, start, end, delta):
    """Rebase one protected region through a single splice event.

    Protected characters must stay continuously adjacent.  A splice whose
    half-open range reaches into the protected range expires the diagnostic
    permanently, even if a later event restores the text.  A splice ending at
    or before the left boundary shifts the region, one starting at or after
    the right boundary leaves it untouched, so boundary insertions are safe.
    """
    if region["cell"] != cell:
        return True
    low = region["start"]
    high = region["end"]
    if end <= low:
        region["start"] = low + delta
        region["end"] = high + delta
        return True
    if start >= high:
        return True
    return False


def _read_spans(fix):
    reads = fix.get("reads")
    if reads is None:
        return []
    if not isinstance(reads, (list, tuple)):
        return None
    return list(reads)


def _analyze(snaps, infos, total, fix, indexer):
    """Validate one diagnostic and rebase its write, or return ``None``."""
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    if not isinstance(view, str):
        return None
    revision = fix.get("revision", 0)
    if not _is_int(revision) or revision < 0 or revision > total:
        return None
    state = snaps[revision]
    if view not in state["views"]:
        return None
    index = indexer.get(revision, view)
    write = index.resolve(fix.get("write"))
    if write is None:
        return None
    spans = _read_spans(fix)
    if spans is None:
        return None
    text = fix.get("text")
    if not isinstance(text, str) or not text or "\n" in text or "\r" in text:
        return None
    if text == write[3]:
        return None
    regions = [
        {"cell": write[0], "start": write[1], "end": write[2], "text": write[3]}
    ]
    for span in spans:
        read = index.resolve(span)
        if read is None:
            return None
        regions.append(
            {"cell": read[0], "start": read[1], "end": read[2], "text": read[3]}
        )
    required = frozenset(region["cell"] for region in regions)
    for cell in required:
        if cell not in state["cells"]:
            return None
    # Protected characters must stay continuously adjacent through later events.
    for position in range(revision, total):
        op, cell, start, end, delta, quiet = infos[position]
        if op == "splice":
            if quiet:
                continue
            for region in regions:
                if not _advance(region, cell, start, end, delta):
                    return None
        elif op == "drop" and cell in required:
            return None
    # The diagnosing view must never lose a cell the diagnostic depends on,
    # even if it regains it later.
    for position in range(revision, total + 1):
        if not snaps[position]["view_sets"].get(view, frozenset()) >= required:
            return None
    final = snaps[total]
    for region in regions:
        cell = final["cells"].get(region["cell"])
        if cell is None:
            return None
        body = cell["body"]
        if region["start"] < 0 or region["end"] > len(body):
            return None
        if body[region["start"] : region["end"]] != region["text"]:
            return None
    anchor = regions[0]
    try:
        name, start_at = wb.locate(final, anchor["cell"], anchor["start"])
        other, end_at = wb.locate(final, anchor["cell"], anchor["end"])
    except Exception:
        return None
    if name != other:
        return None
    return {
        "view": view,
        "cell": anchor["cell"],
        "file": name,
        "start": (start_at[0], start_at[1]),
        "end": (end_at[0], end_at[1]),
        "span": (anchor["start"], anchor["end"]),
        "text": text,
    }


def _conflicting(plans):
    """True when two writes overlap in one cell or one span has two texts."""
    by_span = {}
    for plan in plans:
        key = (plan["cell"], plan["span"])
        by_span.setdefault(key, set()).add(plan["text"])
    for texts in by_span.values():
        if len(texts) > 1:
            return True
    by_cell = {}
    for cell, span in by_span:
        by_cell.setdefault(cell, []).append(span)
    for spans in by_cell.values():
        spans.sort()
        for (low, high), (next_low, _next_high) in zip(spans, spans[1:]):
            if next_low < high:
                return True
    return False


def evaluate(base, events, fixes):
    version = len(events)
    reject = {"kind": "reject", "version": version}
    if not isinstance(fixes, (list, tuple)) or not fixes:
        return reject
    snaps, infos = build(base, events)
    total = len(events)
    indexer = _Indexer(snaps)
    plans = []
    for fix in fixes:
        plan = _analyze(snaps, infos, total, fix, indexer)
        if plan is None:
            return reject
        plans.append(plan)
    writes = {}
    for plan in plans:
        key = (plan["cell"], plan["span"], plan["text"])
        entry = writes.get(key)
        if entry is None:
            writes[key] = {"plan": plan, "views": {plan["view"]}}
        else:
            entry["views"].add(plan["view"])
    if _conflicting(plans):
        return reject
    # A write into text that several views project needs every current view of
    # that cell to request the very same source span and replacement.
    for key, entry in writes.items():
        cell = key[0]
        for name, cells in snaps[total]["view_sets"].items():
            if cell in cells and name not in entry["views"]:
                return reject
    edits = []
    for key in writes:
        plan = writes[key]["plan"]
        edits.append(
            {
                "file": plan["file"],
                "start": [plan["start"][0], plan["start"][1]],
                "end": [plan["end"][0], plan["end"][1]],
                "text": plan["text"],
            }
        )
    edits.sort(key=lambda edit: (edit["file"], edit["start"], edit["end"]))
    if not edits:
        return reject
    return {"kind": "submit", "version": version, "edits": edits}
