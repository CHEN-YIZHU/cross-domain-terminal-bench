"""Rebase lint fixes by physical cell identity and protected character ranges."""

from bisect import bisect_left, bisect_right
from copy import deepcopy

import workbench as wb


class _Batch:
    def __init__(self, message):
        self.state = deepcopy(message["base"])
        self.version = 0
        self.valid = True
        self.required = {}
        self.spans = {}
        self.writes = []
        self._layouts = {}
        self._boundaries = {}
        try:
            for fix in message["fixes"]:
                view = fix["view"]
                write = self._span(view, fix["write"])
                reads = [self._span(view, pair) for pair in fix["reads"]]
                text = fix["text"]
                cell, region = write
                if (not isinstance(text, str) or not text or "\n" in text
                        or "\r" in text
                        or text == self.state["cells"][cell]["body"][region[0]:region[1]]):
                    raise ValueError("Invalid replacement")
                self.writes.append((view, cell, region, text))
                required = self.required.setdefault(view, set())
                required.update(k for k, _ in [write] + reads)
        except (KeyError, ValueError, TypeError, IndexError):
            self.valid = False
        # Base-only lookup data is unnecessary once the diagnostics are bound.
        self._layouts.clear()
        self._boundaries.clear()
        self.advance(message["events"])

    def _span(self, view, pair):
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or any(type(n) is not int for n in pair)):
            raise ValueError("Invalid span")
        a, b = pair
        if a < 0 or b <= a:
            raise ValueError("Empty or reversed span")
        if view not in self._layouts:
            starts, entries = [], []
            at = 0
            for key in self.state["views"][view]:
                body = self.state["cells"][key]["body"]
                at += len(("-- " + key + "\n").encode("utf-8"))
                starts.append(at)
                size = len(body.encode("utf-8"))
                entries.append((key, at, at + size))
                at += size + 1
            self._layouts[view] = starts, entries
        starts, entries = self._layouts[view]
        i = bisect_right(starts, a) - 1
        if i < 0:
            raise ValueError("Span in a wrapper")
        key, start, end = entries[i]
        if b > end:
            raise ValueError("Span outside a body")
        body = self.state["cells"][key]["body"]
        if key not in self._boundaries:
            boundaries = [0]
            size = 0
            for ch in body:
                size += len(ch.encode("utf-8"))
                boundaries.append(size)
            self._boundaries[key] = boundaries
        boundaries = self._boundaries[key]
        x, y = bisect_left(boundaries, a - start), bisect_left(boundaries, b - start)
        if (x >= len(boundaries) or y >= len(boundaries)
                or boundaries[x] != a - start or boundaries[y] != b - start
                or "\n" in body[x:y]):
            raise ValueError("Span crosses a line or character boundary")
        ranges = self.spans.setdefault(key, {})
        region = ranges.setdefault((x, y), [x, y])
        return key, region

    def advance(self, events):
        for event in events:
            if self.valid and event["op"] == "splice":
                key = event["cell"]
                body = self.state["cells"][key]["body"]
                start = wb.offset(body, event["start"])
                end = wb.offset(body, event["end"])
                delta = len(event["text"]) - (end - start)
                for region in self.spans.get(key, {}).values():
                    a, b = region
                    if ((start < end and start < b and end > a)
                            or (start == end and a < start < b and event["text"])):
                        self.valid = False
                        break
                    if end <= a:
                        region[0] += delta
                        region[1] += delta
            wb.apply(self.state, event)
            self.version += 1
            if self.valid and event["op"] in ("view", "drop"):
                for view, required in self.required.items():
                    if not required.issubset(self.state["views"].get(view, [])):
                        self.valid = False
                        break

    def reply(self):
        reject = {"kind": "reject", "version": self.version}
        if not self.valid:
            return reject
        requests = {}
        for view, cell, region, text in self.writes:
            a, b = region
            requests.setdefault((cell, a, b, text), set()).add(view)
        owners = {}
        for view, cells in self.state["views"].items():
            for cell in cells:
                owners.setdefault(cell, set()).add(view)
        targets = sorted(requests)
        previous_cell = None
        previous_end = -1
        for cell, a, b, text in targets:
            if requests[(cell, a, b, text)] != owners.get(cell, set()):
                return reject
            if cell == previous_cell and a < previous_end:
                return reject
            previous_cell, previous_end = cell, b
        edits = []
        for cell, a, b, text in targets:
            file, start = wb.locate(self.state, cell, a)
            _, end = wb.locate(self.state, cell, b)
            edits.append({"file": file, "start": start, "end": end, "text": text})
        return {"kind": "submit", "version": self.version, "edits": edits}


_batch = None


def handle(message):
    global _batch
    if message["kind"] == "start":
        _batch = _Batch(message)
    elif message["kind"] == "stale" and _batch is not None:
        _batch.advance(message["events"])
    else:
        return {"kind": "reject", "version": 0}
    return _batch.reply()
