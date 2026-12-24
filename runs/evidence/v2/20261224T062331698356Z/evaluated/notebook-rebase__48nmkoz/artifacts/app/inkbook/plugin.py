"""Inkbook editor integration.

This module is the only sanctioned channel for a quick fix to reach the editor.
It rebuilds the authoritative document history from the batch's own events,
re-evaluates every diagnostic against the exact revision it inspected, and
emits a single safe physical proposal - or an explicit rejection.  Every
decision follows from the message and the trusted editor API in ``workbench``;
nothing reads the clock, the filesystem or randomness.

The legacy entry points are preserved: the first call is ``start`` and an
optional follow-up is ``stale`` carrying more user events.  All state lives in
module globals, so one process handles one batch (including its retry).
"""

import copy
from collections import defaultdict

try:  # The trusted editor API, restored by the host during grading.
    import workbench as _wb
except Exception:  # pragma: no cover - exercised only if the host relocates it
    _wb = None


# ---------------------------------------------------------------------------
# Self-contained mirror of the editor API (used only if workbench is missing)
# ---------------------------------------------------------------------------

def _units(s):
    return len(s.encode("utf-16-le")) // 2


def _offset(body, point):
    line, col = point
    rows = body.split("\n")
    prefix = rows[line].encode("utf-16-le")[: 2 * col].decode("utf-16-le")
    return sum(len(r) + 1 for r in rows[:line]) + len(prefix)


def _position(body, index):
    before = body[:index]
    return [before.count("\n"), _units(before.rsplit("\n", 1)[-1])]


def _virtual(state, view):
    return "".join(
        "-- " + c + "\n" + state["cells"][c]["body"] + "\n"
        for c in state["views"][view]
    )


def _render(state):
    files = {}
    for name, cells in state["files"].items():
        pieces = []
        for key in cells:
            c = state["cells"][key]
            rows = [c["lead"], "```sql #" + key]
            rows += [" " * c["pad"] + line for line in c["body"].split("\n")]
            rows.append("```")
            pieces.extend(r + c["eol"] for r in rows)
        files[name] = "".join(pieces)
    return files


def _locate(state, key, index):
    for file, cells in state["files"].items():
        line = 0
        for k in cells:
            c = state["cells"][k]
            if k == key:
                y, x = _position(c["body"], index)
                return file, [line + 2 + y, x + c["pad"]]
            line += 4 + c["body"].count("\n")
    raise KeyError(key)


def _apply(state, event):
    kind = event["op"]
    if kind == "view":
        if event["cells"]:
            state["views"][event["view"]] = list(event["cells"])
        else:
            state["views"].pop(event["view"], None)
        return
    k = event["cell"]
    c = state["cells"][k]
    if kind == "splice":
        s = c["body"]
        c["body"] = (
            s[: _offset(s, event["start"])] + event["text"] + s[_offset(s, event["end"]) :]
        )
    elif kind == "style":
        for field in ("pad", "eol", "lead"):
            c[field] = event[field]
    elif kind in ("move", "drop"):
        next(ids for ids in state["files"].values() if k in ids).remove(k)
        if kind == "move":
            state["files"][event["file"]].insert(event["index"], k)
        else:
            del state["cells"][k]
            for cells in state["views"].values():
                if k in cells:
                    cells.remove(k)
    else:
        raise ValueError(kind)


def _resolve():
    """Return an object exposing the editor API functions in use."""
    return _wb if _wb is not None else _Compat


class _Compat(object):
    units = staticmethod(_units)
    offset = staticmethod(_offset)
    position = staticmethod(_position)
    virtual = staticmethod(_virtual)
    render = staticmethod(_render)
    locate = staticmethod(_locate)
    apply = staticmethod(_apply)


# ---------------------------------------------------------------------------
# Geometry: byte-addressable view of a cell body
# ---------------------------------------------------------------------------

class _Geometry(object):
    """Cache of encoded cell bodies for mapping view byte spans to code points.

    ``virtual`` lays a view out as ``"-- " + id + "\\n" + body + "\\n"`` per cell.
    Fix spans are UTF-8 byte ranges into that text, so we need the encoded body
    of each cell to translate a byte offset back to a code point index.
    """

    __slots__ = ("cells", "enc", "pre")

    def __init__(self, state):
        self.cells = state["cells"]
        self.enc = {}
        self.pre = {}

    def _encode(self, c):
        enc = self.enc.get(c)
        if enc is None:
            enc = self.cells[c]["body"].encode("utf-8")
            self.enc[c] = enc
            self.pre[c] = len(("-- " + c + "\n").encode("utf-8"))
        return enc

    def view(self, state, name):
        vcells = state["views"].get(name)
        if vcells is None:
            return None
        pieces = []
        pos = 0
        for c in vcells:
            if c not in self.cells:
                return None
            enc = self._encode(c)
            plen = self.pre[c]
            pieces.append(("pre", c, pos, pos + plen))
            pos += plen
            blen = len(enc)
            pieces.append(("body", c, pos, pos + blen))
            pos += blen
            pieces.append(("suf", c, pos, pos + 1))
            pos += 1
        return pieces

    def map(self, pieces, a, b):
        """Map view byte span [a,b) to ``(cell, start, end)`` code points.

        Returns ``None`` for empty spans, spans touching a wrapper, spans that
        cross a cell boundary or a newline, and spans misaligned to a character
        boundary.
        """
        if type(a) is not int or type(b) is not int:
            return None
        if a < 0 or b < 0 or a >= b:
            return None
        for kind, cell, bs, be in pieces:
            if bs <= a < be:
                if kind != "body":
                    return None
                if b > be:
                    return None
                ra = a - bs
                rb = b - bs
                enc = self._encode(cell)
                try:
                    ai = len(enc[:ra].decode("utf-8"))
                    bi = len(enc[:rb].decode("utf-8"))
                except UnicodeDecodeError:
                    return None
                if ai >= bi:
                    return None
                body = self.cells[cell]["body"]
                if "\n" in body[ai:bi]:
                    return None
                return cell, ai, bi
        return None


# ---------------------------------------------------------------------------
# Fix capture and protection tracking
# ---------------------------------------------------------------------------

class _Fix(object):
    __slots__ = ("view", "prot", "write", "required", "expired", "text")

    def __init__(self, view, prot, write, required, text):
        self.view = view
        self.prot = prot          # list of [cell, start_cp, length_cp]
        self.write = write        # the write prot entry
        self.required = required  # frozenset of cells the diagnosis needs
        self.expired = False
        self.text = text


def _capture(fix, state, geom, view_cache):
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    if not isinstance(view, str):
        return None
    if view in view_cache:
        pieces = view_cache[view]
    else:
        pieces = geom.view(state, view)
        view_cache[view] = pieces
    if pieces is None:
        return None

    write = fix.get("write")
    if not isinstance(write, (list, tuple)) or len(write) != 2:
        return None
    mapped = geom.map(pieces, write[0], write[1])
    if mapped is None:
        return None
    cell, ai, bi = mapped
    write_prot = [cell, ai, bi - ai]
    prot = [write_prot]
    required = {cell}

    reads = fix.get("reads") or []
    if not isinstance(reads, (list, tuple)):
        return None
    for r in reads:
        if not isinstance(r, (list, tuple)) or len(r) != 2:
            return None
        m = geom.map(pieces, r[0], r[1])
        if m is None:
            return None
        rc, ra, rb = m
        prot.append([rc, ra, rb - ra])
        required.add(rc)

    text = fix.get("text")
    if not isinstance(text, str) or not text:
        return None
    if "\n" in text or "\r" in text:
        return None
    if text == state["cells"][cell]["body"][ai:bi]:
        return None

    return _Fix(view, prot, write_prot, frozenset(required), text)


def _apply_event(state, event, api):
    """Apply one event, returning protection info for splices and drops."""
    op = event["op"]
    if op == "splice":
        cell = event["cell"]
        body = state["cells"][cell]["body"]
        s = api.offset(body, event["start"])
        e = api.offset(body, event["end"])
        text = event["text"]
        api.apply(state, event)
        return ("splice", cell, s, e, len(text))
    if op == "drop":
        cell = event["cell"]
        api.apply(state, event)
        return ("drop", cell)
    api.apply(state, event)
    return None


def _advance(fix_states, info, views):
    """Shift protection indices after one user event; expire broken fixes."""
    if info is not None and info[0] == "splice":
        _, cell, s, e, newlen = info
        if s == e and newlen == 0:
            info = None  # empty insertion: the body is byte-identical
        else:
            tail = newlen - (e - s)
            for st in fix_states:
                if st.expired:
                    continue
                for pr in st.prot:
                    if pr[0] != cell:
                        continue
                    p = pr[1]
                    plen = pr[2]
                    if e <= p:
                        pr[1] = p + tail
                    elif s >= p + plen:
                        continue
                    else:
                        st.expired = True
                        break
    elif info is not None and info[0] == "drop":
        cell = info[1]
        for st in fix_states:
            if st.expired:
                continue
            for pr in st.prot:
                if pr[0] == cell:
                    st.expired = True
                    break

    for st in fix_states:
        if st.expired:
            continue
        vcells = views.get(st.view)
        if vcells is None or not st.required.issubset(vcells):
            st.expired = True


# ---------------------------------------------------------------------------
# Proposal construction
# ---------------------------------------------------------------------------

def _reject(version):
    return {"kind": "reject", "version": version}


def _evaluate(pending):
    api = _resolve()
    base = pending["base"]
    events = pending["events"]
    fixes = pending["fixes"]
    version = len(events)
    n = len(fixes)
    if n == 0:
        return _reject(version)

    by_rev = defaultdict(list)
    for idx in range(n):
        fix = fixes[idx]
        if not isinstance(fix, dict):
            return _reject(version)
        r = fix.get("revision", 0)
        if type(r) is not int:
            return _reject(version)
        if r < 0 or r > version:
            return _reject(version)
        by_rev[r].append(idx)

    state = copy.deepcopy(base)
    fix_states = [None] * n
    live = []

    for i in range(version + 1):
        group = by_rev.get(i)
        if group:
            geom = _Geometry(state)
            cache = {}
            for idx in group:
                st = _capture(fixes[idx], state, geom, cache)
                if st is None:
                    return _reject(version)
                fix_states[idx] = st
                live.append(st)
        if i == version:
            break
        info = _apply_event(state, events[i], api)
        if live:
            _advance(live, info, state["views"])

    for st in fix_states:
        if st is None or st.expired:
            return _reject(version)

    # Rebased physical write targets: (cell, start_cp, length_cp, text, view)
    targets = []
    for st in fix_states:
        w = st.write
        targets.append((w[0], w[1], w[2], st.text, st.view))

    by_cell = defaultdict(list)
    for t in targets:
        by_cell[t[0]].append(t)

    views = state["views"]
    for cell, ts in by_cell.items():
        # Shared text requires every fix on it to agree on span and replacement.
        span_text = {}
        for t in ts:
            key = (t[1], t[2])
            prior = span_text.get(key)
            if prior is not None and prior != t[3]:
                return _reject(version)
            span_text[key] = t[3]

        spans = sorted(span_text)
        max_end = None
        for start, length in spans:
            if max_end is not None and start < max_end:
                return _reject(version)  # nonidentical overlapping write spans
            end = start + length
            if max_end is None or end > max_end:
                max_end = end

        target_set = set(
            (start, length, text) for (start, length), text in span_text.items()
        )
        # Every current view that uses the cell must request exactly these writes.
        for vname, vcells in views.items():
            if cell in vcells:
                requested = set(
                    (t[1], t[2], t[3]) for t in ts if t[4] == vname
                )
                if requested != target_set:
                    return _reject(version)

    # Merge identical writes only in the output.
    unique = {}
    for cell, start, length, text, _view in targets:
        unique[(cell, start, length, text)] = None

    edits = []
    for cell, start, length, text in unique:
        try:
            fname, spt = api.locate(state, cell, start)
            _f, ept = api.locate(state, cell, start + length)
        except (KeyError, IndexError, ValueError, AttributeError):
            return _reject(version)
        edits.append(
            {"file": fname, "start": list(spt), "end": list(ept), "text": text}
        )

    edits.sort(key=lambda e: (e["file"], -e["start"][0], -e["start"][1]))
    return {"kind": "submit", "version": version, "edits": edits}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

_pending = None


def handle(message):
    global _pending
    if not isinstance(message, dict):
        return _reject(0)
    kind = message.get("kind")

    if kind == "start":
        _pending = {
            "base": message["base"],
            "events": list(message.get("events") or []),
            "fixes": list(message.get("fixes") or []),
        }
        try:
            return _evaluate(_pending)
        except Exception:
            return _reject(len(_pending["events"]))

    if kind == "stale":
        if _pending is None:
            return _reject(0)
        _pending["events"] = _pending["events"] + list(message.get("events") or [])
        try:
            return _evaluate(_pending)
        except Exception:
            return _reject(len(_pending["events"]))

    return _reject(len(_pending["events"]) if _pending is not None else 0)
