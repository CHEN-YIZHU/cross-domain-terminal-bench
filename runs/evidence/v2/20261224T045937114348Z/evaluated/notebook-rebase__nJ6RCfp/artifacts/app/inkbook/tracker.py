"""Snapshots of the document, event replay and lint-text geometry."""

from copy import deepcopy


def clone(state):
    """A private deep copy of an editor snapshot."""
    return deepcopy(state)


def utf16_width(text):
    """Number of UTF-16 code units in ``text``."""
    return len(text.encode("utf-16-le")) // 2


def _line_start(body, line):
    """Character index where ``line`` begins inside ``body``."""
    if line <= 0:
        return 0
    pos = 0
    for _ in range(line):
        nxt = body.find("\n", pos)
        if nxt < 0:
            return len(body)
        pos = nxt + 1
    return pos


def point_index(body, point):
    """Character index in ``body`` for a [line, UTF-16 column] point."""
    line = point[0]
    col = point[1]
    pos = _line_start(body, line)
    if col <= 0:
        return pos
    stop = body.find("\n", pos)
    row = body[pos:] if stop < 0 else body[pos:stop]
    if col >= utf16_width(row):
        return pos + len(row)
    return pos + len(row.encode("utf-16-le")[: 2 * col].decode("utf-16-le"))


def apply_event(state, event):
    """Apply one authoritative event in place.

    A splice returns ``(cell, left, right, inserted)`` so callers can rebase
    protected spans; every other event returns ``None``.
    """
    op = event["op"]
    if op == "view":
        if event["cells"]:
            state["views"][event["view"]] = list(event["cells"])
        else:
            state["views"].pop(event["view"], None)
        return None
    key = event["cell"]
    cell = state["cells"][key]
    if op == "splice":
        body = cell["body"]
        left = point_index(body, event["start"])
        right = point_index(body, event["end"])
        if right < left:
            right = left
        text = event["text"]
        cell["body"] = body[:left] + text + body[right:]
        return key, left, right, len(text)
    if op == "style":
        for field in ("pad", "eol", "lead"):
            cell[field] = event[field]
        return None
    if op in ("move", "drop"):
        for ids in state["files"].values():
            if key in ids:
                ids.remove(key)
                break
        if op == "move":
            state["files"][event["file"]].insert(event["index"], key)
        else:
            del state["cells"][key]
            for cells in state["views"].values():
                while key in cells:
                    cells.remove(key)
        return None
    raise ValueError(op)


class LintView:
    """The lint text of one view, indexed by UTF-8 byte offsets."""

    __slots__ = ("raw", "regions")

    def __init__(self, state, view):
        parts = []
        regions = []
        octets = 0
        for key in state["views"][view]:
            head = "-- " + key + "\n"
            parts.append(head)
            octets += len(head.encode("utf-8"))
            body = state["cells"][key]["body"]
            if body:
                size = len(body.encode("utf-8"))
                regions.append((octets, octets + size, key))
                parts.append(body)
                octets += size
            parts.append("\n")
            octets += 1
        self.raw = "".join(parts).encode("utf-8")
        self.regions = regions

    def resolve(self, span, label):
        """Byte span -> (cell, body start, body end, text) or raise."""
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            raise Invalid("%s span is malformed" % label)
        left = span[0]
        right = span[1]
        for edge in (left, right):
            if isinstance(edge, bool) or not isinstance(edge, int):
                raise Invalid("%s span is malformed" % label)
        raw = self.raw
        if left < 0 or right > len(raw) or left >= right:
            raise Invalid("%s span is empty or out of range" % label)
        for edge in (left, right):
            if 0 < edge < len(raw) and (raw[edge] & 0xC0) == 0x80:
                raise Invalid("%s span is not on character boundaries" % label)
        try:
            chunk = raw[left:right].decode("utf-8")
        except UnicodeDecodeError:
            raise Invalid("%s span is not on character boundaries" % label)
        if "\n" in chunk:
            raise Invalid("%s span crosses a line" % label)
        for octet_start, octet_end, key in self.regions:
            if octet_start <= left and right <= octet_end:
                start = len(raw[octet_start:left].decode("utf-8"))
                return key, start, start + len(chunk), chunk
        raise Invalid("%s span is not inside one cell body" % label)


class Invalid(Exception):
    """Raised when a message cannot be applied safely."""
