"""Translate base-snapshot diagnostics into identity-preserving editor edits."""

from copy import deepcopy

import workbench as wb


class _Batch:
    def __init__(self, message):
        self.state = deepcopy(message["base"])
        self.version = 0
        self.unsafe = False
        self.spans = []
        self.fixes = []
        self._load_fixes(message["fixes"])
        self.advance(message["events"])

    def _load_fixes(self, fixes):
        # Index only body bytes, leaving virtual headers and separators unmapped.
        layouts = {}
        boundaries = {}
        spans = {}

        def layout(view):
            if view not in layouts:
                result = []
                offset = 0
                for key in self.state["views"][view]:
                    offset += len(("-- " + key + "\n").encode("utf-8"))
                    body = self.state["cells"][key]["body"]
                    length = len(body.encode("utf-8"))
                    result.append((offset, offset + length, key))
                    offset += length + 1
                layouts[view] = result
            return layouts[view]

        def span(view, pair):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("invalid span")
            a, b = pair
            if type(a) is not int or type(b) is not int or not 0 <= a < b:
                raise ValueError("invalid offsets")
            for lo, hi, key in layout(view):
                if lo <= a < b <= hi:
                    body = self.state["cells"][key]["body"]
                    if key not in boundaries:
                        # -1 marks the interior of a UTF-8 encoded character.
                        table = [-1] * (len(body.encode("utf-8")) + 1)
                        byte = 0
                        table[0] = 0
                        for i, ch in enumerate(body):
                            byte += len(ch.encode("utf-8"))
                            table[byte] = i + 1
                        boundaries[key] = table
                    table = boundaries[key]
                    start, end = table[a - lo], table[b - lo]
                    if start < 0 or end < 0 or "\n" in body[start:end]:
                        raise ValueError("not one body line")
                    identity = (key, start, end)
                    if identity not in spans:
                        tracked = [key, start, end]
                        spans[identity] = tracked
                        self.spans.append(tracked)
                    return spans[identity]
            raise ValueError("span outside body")

        try:
            for fix in fixes:
                view = fix["view"]
                write = span(view, fix["write"])
                reads = [span(view, pair) for pair in fix["reads"]]
                required = {p[0] for p in [write] + reads}
                self.fixes.append((view, write, fix["text"], required))
        except (ValueError, KeyError, TypeError, IndexError):
            self.unsafe = True

    def advance(self, events):
        for event in events:
            if not self.unsafe and event["op"] == "splice":
                key = event["cell"]
                body = self.state["cells"][key]["body"]
                left = wb.offset(body, event["start"])
                right = wb.offset(body, event["end"])
                delta = len(event["text"]) - (right - left)
                for protected in self.spans:
                    cell, a, b = protected
                    if cell != key:
                        continue
                    if left == right:
                        if event["text"] and a < left < b:
                            self.unsafe = True
                            break
                    elif left < b and right > a:
                        self.unsafe = True
                        break
                    # An insertion at the left edge belongs before the span;
                    # at the right edge it belongs after it.
                    if right <= a:
                        protected[1] += delta
                        protected[2] += delta
            wb.apply(self.state, event)
            self.version += 1
            if not self.unsafe:
                for view, _, _, required in self.fixes:
                    if not required.issubset(self.state["views"].get(view, ())):
                        self.unsafe = True
                        break

    def reply(self):
        reject = {"kind": "reject", "version": self.version}
        if self.unsafe:
            return reject

        # Requests are about physical source spans, irrespective of view order.
        requests = {}
        for view, span, text, _ in self.fixes:
            cell, a, b = span
            requests.setdefault((cell, a, b, text), set()).add(view)

        owners = {}
        for view, cells in self.state["views"].items():
            for cell in cells:
                owners.setdefault(cell, set()).add(view)
        by_cell = {}
        for (cell, a, b, text), views in requests.items():
            if not owners.get(cell, set()).issubset(views):
                return reject
            by_cell.setdefault(cell, []).append((a, b, text))

        edits = []
        for cell, writes in by_cell.items():
            writes.sort()
            previous_end = -1
            for a, b, text in writes:
                if a < previous_end:
                    return reject
                previous_end = b
                file, start = wb.locate(self.state, cell, a)
                _, end = wb.locate(self.state, cell, b)
                edits.append({"file": file, "start": start, "end": end, "text": text})
        edits.sort(key=lambda e: (e["file"], e["start"]), reverse=True)
        return {"kind": "submit", "version": self.version, "edits": edits}


_batch = None


def handle(message):
    """Keep the original diagnostics alive across the host's stale retry."""
    global _batch
    if message["kind"] == "start":
        _batch = _Batch(message)
    elif message["kind"] == "stale" and _batch is not None:
        _batch.advance(message["events"])
    else:
        return {"kind": "reject", "version": 0}
    return _batch.reply()
