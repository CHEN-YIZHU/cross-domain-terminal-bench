"""Rebase lint fixes by cell identity and continuously preserved source spans."""

from bisect import bisect_right
from copy import deepcopy

import workbench as wb


class _Batch:
    def __init__(self, message):
        self.state = deepcopy(message["base"])
        self.version = 0
        self.safe = True
        self.fixes = []
        self.spans = {}
        self.by_cell = {}
        self.layouts = {}
        for fix in message["fixes"]:
            view = fix["view"]
            write = self._span(view, fix["write"])
            reads = [self._span(view, span) for span in fix["reads"]]
            if write is None or any(span is None for span in reads):
                self.safe = False
                continue
            text = fix["text"]
            cell, start, end = write
            old = self.state["cells"][cell]["body"][start:end]
            if not text or "\n" in text or "\r" in text or text == old:
                self.safe = False
            required = {span[0] for span in [write] + reads}
            self.fixes.append((view, write, required, text))
        self.replay(message["events"])

    def _layout(self, view):
        if view not in self.state["views"]:
            return None
        if view not in self.layouts:
            starts, bodies = [], []
            at = 0
            for cell in self.state["views"][view]:
                at += len(("-- " + cell + "\n").encode("utf-8"))
                body = self.state["cells"][cell]["body"].encode("utf-8")
                starts.append(at)
                bodies.append((cell, body))
                at += len(body) + 1
            self.layouts[view] = starts, bodies
        return self.layouts[view]

    def _span(self, view, bounds):
        if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
                or any(type(n) is not int for n in bounds)):
            return None
        a, b = bounds
        layout = self._layout(view)
        if layout is None or a < 0 or a >= b:
            return None
        starts, bodies = layout
        index = bisect_right(starts, a) - 1
        if index < 0:
            return None
        cell, body = bodies[index]
        a, b = a - starts[index], b - starts[index]
        if b > len(body):
            return None
        try:
            before = body[:a].decode("utf-8")
            target = body[a:b].decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not target or "\n" in target:
            return None
        key = (cell, len(before), len(before) + len(target))
        if key not in self.spans:
            # Mutable positions shared by all diagnostics using this source span.
            tracked = [key[1], key[2]]
            self.spans[key] = tracked
            self.by_cell.setdefault(cell, []).append(tracked)
        return key

    def replay(self, events):
        for event in events:
            self.version += 1
            if not self.safe:
                continue
            op = event["op"]
            if op == "splice":
                cell = event["cell"]
                body = self.state["cells"][cell]["body"]
                a = wb.offset(body, event["start"])
                b = wb.offset(body, event["end"])
                size = len(event["text"])
                delta = size - (b - a)
                for span in self.by_cell.get(cell, ()):
                    start, end = span
                    if a == b:
                        if not size:
                            continue
                        if start < a < end:
                            self.safe = False
                        elif a <= start:
                            span[0] += delta
                            span[1] += delta
                    elif a < end and b > start:
                        self.safe = False
                    elif b <= start:
                        span[0] += delta
                        span[1] += delta
            wb.apply(self.state, event)
            # View membership is a continuous requirement, even across a retry.
            for view, write, required, text in self.fixes:
                if not required.issubset(self.state["views"].get(view, ())):
                    self.safe = False

    def proposal(self):
        reject = {"kind": "reject", "version": self.version}
        if not self.safe:
            return reject
        users = {}
        for view, cells in self.state["views"].items():
            for cell in cells:
                users.setdefault(cell, set()).add(view)
        requests = {}
        for view, write, required, text in self.fixes:
            cell = write[0]
            start, end = self.spans[write]
            key = (cell, start, end)
            if key in requests:
                replacement, views = requests[key]
                if replacement != text:
                    return reject
                views.add(view)
            else:
                requests[key] = (text, {view})
        # Sorting by offsets also detects containment and partial overlaps.
        previous = {}
        edits = []
        for (cell, start, end), (text, views) in sorted(requests.items()):
            if views != users.get(cell, set()):
                return reject
            if start < previous.get(cell, -1):
                return reject
            previous[cell] = end
            file, p = wb.locate(self.state, cell, start)
            _, q = wb.locate(self.state, cell, end)
            edits.append({"file": file, "start": p, "end": q, "text": text})
        return {"kind": "submit", "version": self.version, "edits": edits}


_batch = None


def handle(message):
    global _batch
    if message["kind"] == "start":
        _batch = _Batch(message)
    elif message["kind"] == "stale" and _batch is not None:
        _batch.replay(message["events"])
    else:
        return {"kind": "reject", "version": 0}
    return _batch.proposal()
