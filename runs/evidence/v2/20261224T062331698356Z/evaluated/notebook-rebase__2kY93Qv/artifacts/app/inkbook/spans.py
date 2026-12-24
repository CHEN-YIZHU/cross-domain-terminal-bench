"""Locate protocol spans inside the lint text of a view."""


class Bytes:
    """Per-request cache of UTF-8 encodings keyed by body identity."""

    def __init__(self):
        self._cache = {}

    def of(self, body):
        entry = self._cache.get(id(body))
        if entry is None:
            entry = (body, body.encode("utf-8"))
            self._cache[id(body)] = entry
        return entry[1]


class ViewIndex:
    """UTF-8 byte layout of ``virtual(state, view)`` at one revision."""

    def __init__(self, snap, view, bytes_cache):
        self.segments = []
        self.size = -1
        self.bytes = bytes_cache
        cells = snap.get("views", {}).get(view)
        if cells is None:
            return
        position = 0
        for cid in cells:
            cell = snap["cells"].get(cid)
            if cell is None:
                self.segments = []
                return
            body = cell["body"]
            raw = bytes_cache.of(body)
            start = position + len("-- ") + len(cid.encode("utf-8")) + 1
            end = start + len(raw)
            self.segments.append((cid, start, end, body))
            position = end + 1
        self.size = position

    def resolve(self, span):
        """Return ``(cell, start, end, text)`` in code points, or ``None``.

        A span is accepted only when it covers nonempty text that lies wholly
        inside one body line of one cell, on valid character boundaries.
        """
        if self.size < 0:
            return None
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            return None
        low, high = span
        for value in (low, high):
            if isinstance(value, bool) or not isinstance(value, int):
                return None
        if low < 0 or high <= low or high > self.size:
            return None
        for cid, start, end, body in self.segments:
            if low < start or high > end:
                continue
            raw = self.bytes.of(body)
            low_local = low - start
            high_local = high - start
            try:
                head = raw[:low_local].decode("utf-8")
                middle = raw[low_local:high_local].decode("utf-8")
            except UnicodeDecodeError:
                return None
            if not middle or "\n" in middle:
                return None
            begin = len(head)
            return cid, begin, begin + len(middle), middle
        return None
