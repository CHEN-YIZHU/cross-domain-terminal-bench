"""Evaluation of one Inkbook batch.

Every fix is checked against the document as it looked at its own revision.
Its protected text is then followed through every later user event; a fix is
expired when the original characters stop being contiguous or when its view
loses one of its required cells.  Surviving writes are rebased onto the latest
snapshot, checked for agreement between the views sharing a cell, and turned
into minimal single-line host edits.
"""

from .tracker import Invalid, LintView, apply_event, clone, utf16_width

OK = "ok"


class Fix:
    """One fix together with the body ranges it protects right now."""

    __slots__ = ("order", "view", "text", "spans", "required", "expired")

    def __init__(self, order, view, text, write, reads):
        self.order = order
        self.view = view
        self.text = text
        self.spans = []
        self.required = []
        for key, lo, hi in [write] + list(reads):
            self.spans.append([key, lo, hi])
            if key not in self.required:
                self.required.append(key)
        self.expired = False

    @property
    def write(self):
        return self.spans[0]

    def splice(self, key, left, right, added):
        """Rebase this fix's spans through a splice of one cell body."""
        if self.expired:
            return
        delta = added - (right - left)
        for span in self.spans:
            if span[0] != key:
                continue
            lo = span[1]
            hi = span[2]
            if right <= lo:
                span[1] = lo + delta
                span[2] = hi + delta
            elif left >= hi:
                continue
            else:
                self.expired = True
                return

    def drop(self, key):
        if key in self.required:
            self.expired = True

    def view_replaced(self, cells):
        if self.expired:
            return
        if not cells:
            self.expired = True
            return
        for key in self.required:
            if key not in cells:
                self.expired = True
                return


# --------------------------------------------------------------------------
# fix parsing


def parse_fix(order, state, fix, lint_cache):
    """Validate one fix against the snapshot of its own revision."""
    if not isinstance(fix, dict):
        raise Invalid("fix is malformed")
    view = fix.get("view")
    if not isinstance(view, str) or view not in state["views"]:
        raise Invalid("fix names a view that does not exist")
    text = fix.get("text")
    if not isinstance(text, str) or not text or "\n" in text or "\r" in text:
        raise Invalid("fix text is not a single nonempty line")
    lint = lint_cache.get(view)
    if lint is None:
        lint = LintView(state, view)
        lint_cache[view] = lint
    write = lint.resolve(fix.get("write"), "write")
    if write[3] == text:
        raise Invalid("fix text does not change its target")
    raw_reads = fix.get("reads")
    if raw_reads is None:
        raw_reads = []
    if not isinstance(raw_reads, (list, tuple)):
        raise Invalid("fix reads are malformed")
    reads = []
    for span in raw_reads:
        key, lo, hi, _old = lint.resolve(span, "read")
        reads.append((key, lo, hi))
    return Fix(order, view, text, write[:3], reads)


# --------------------------------------------------------------------------
# host edits


def cell_origins(state):
    """Map every cell to its file and the raw line of its first body row."""
    origins = {}
    for name, ids in state["files"].items():
        line = 0
        for key in ids:
            if key not in origins:
                origins[key] = (name, line + 2)
            line += 4 + state["cells"][key]["body"].count("\n")
    return origins


def body_point(body, index):
    """Body character index -> [line, UTF-16 column]."""
    before = body[:index]
    return [before.count("\n"), utf16_width(before.rsplit("\n", 1)[-1])]


def host_edit(state, origins, key, lo, hi, text):
    """Minimal single-line raw Markdown edit for one rebased body range."""
    cell = state["cells"].get(key)
    if cell is None:
        raise Invalid("cell %r is gone" % (key,))
    body = cell["body"]
    if lo < 0 or hi > len(body) or lo >= hi:
        raise Invalid("edit range is outside the cell body")
    if "\n" in body[lo:hi]:
        raise Invalid("edit range crosses a body line")
    origin = origins.get(key)
    if origin is None:
        raise Invalid("cell %r is not in any file" % (key,))
    name, first = origin
    start = body_point(body, lo)
    end = body_point(body, hi)
    if start[0] != end[0]:
        raise Invalid("edit range crosses a body line")
    pad = cell["pad"]
    row = first + start[0]
    return {
        "file": name,
        "start": [row, pad + start[1]],
        "end": [row, pad + end[1]],
        "text": text,
    }


# --------------------------------------------------------------------------
# shared cells


def plan_writes(state, fixes):
    """Group rebased writes per cell, refusing any conflict or lone write."""
    per_cell = {}
    requested = {}
    for fix in fixes:
        key, lo, hi = fix.write
        entry = (lo, hi, fix.text)
        per_cell.setdefault(key, {})[entry] = True
        requested.setdefault((fix.view, key), set()).add(entry)

    planned = []
    for key, table in per_cell.items():
        entries = list(table)
        for index in range(len(entries)):
            lo_a, hi_a, _a = entries[index]
            for other in range(index + 1, len(entries)):
                lo_b, hi_b, _b = entries[other]
                if lo_a < hi_b and lo_b < hi_a:
                    raise Invalid("conflicting writes in %r" % (key,))
        wanted = set(entries)
        for view, cells in state["views"].items():
            if key in cells and requested.get((view, key), set()) != wanted:
                raise Invalid("view %r does not request every write in %r" % (view, key))
        for entry in entries:
            planned.append((key, entry))
    return planned


# --------------------------------------------------------------------------
# batch


def evaluate(base, events, fixes):
    """Evaluate a whole batch; returns ``(kind, edits)``."""
    if not isinstance(fixes, (list, tuple)):
        raise Invalid("fixes are malformed")
    total = len(events)

    buckets = {}
    for order, fix in enumerate(fixes):
        if not isinstance(fix, dict):
            raise Invalid("fix is malformed")
        revision = fix.get("revision", 0)
        if revision is None:
            revision = 0
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise Invalid("fix revision is not an integer")
        if revision < 0 or revision > total:
            raise Invalid("fix revision is outside the batch")
        buckets.setdefault(revision, []).append((order, fix))

    state = clone(base)
    live = []
    for revision in range(total + 1):
        group = buckets.get(revision)
        if group:
            cache = {}
            for order, fix in group:
                live.append(parse_fix(order, state, fix, cache))
        if revision == total:
            break
        event = events[revision]
        change = apply_event(state, event)
        op = event["op"]
        if op == "splice":
            key, left, right, added = change
            for fix in live:
                fix.splice(key, left, right, added)
        elif op == "drop":
            for fix in live:
                fix.drop(event["cell"])
        elif op == "view":
            name = event["view"]
            if any(fix.view == name for fix in live):
                cells = state["views"].get(name)
                for fix in live:
                    if fix.view == name:
                        fix.view_replaced(cells)

    for fix in live:
        if fix.expired:
            raise Invalid("a protected span of fix %d was disturbed" % fix.order)
    surviving = []
    for fix in live:
        cells = state["views"].get(fix.view)
        if not cells:
            raise Invalid("view %r is gone" % (fix.view,))
        for key in fix.required:
            if key not in cells:
                raise Invalid("view %r lost a required cell" % (fix.view,))
        surviving.append(fix)
    planned = plan_writes(state, surviving)
    origins = cell_origins(state)
    edits = [
        host_edit(state, origins, key, lo, hi, text)
        for key, (lo, hi, text) in planned
    ]
    edits.sort(
        key=lambda item: (
            item["file"],
            item["start"][0],
            item["start"][1],
            item["end"][0],
            item["end"][1],
        )
    )
    return OK, edits
