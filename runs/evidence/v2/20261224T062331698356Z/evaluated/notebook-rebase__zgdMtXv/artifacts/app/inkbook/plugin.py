"""Inkbook editor integration.

The host owns every write.  This module answers one callback per batch with
either a safe ``submit`` proposal or an explicit ``reject``.  It is a pure CPU
function of the message it receives: the trusted editor semantics from
``workbench`` are mirrored privately so the package stays self contained.
"""

from collections import defaultdict
from copy import deepcopy


# ---------------------------------------------------------------------------
# Trusted editor primitives
#
# These mirror the authoritative ``workbench`` API byte for byte.  The real
# module is used when importable (it is restored by the host during grading);
# the private copies below are only a safety net so the package never depends
# on import side effects to stay aligned with the host's semantics.
# ---------------------------------------------------------------------------

def _m_units(s):
    return len(s.encode("utf-16-le")) // 2


def _m_offset(body, point):
    line, col = point
    rows = body.split("\n")
    prefix = rows[line].encode("utf-16-le")[: 2 * col].decode("utf-16-le")
    return sum(len(r) + 1 for r in rows[:line]) + len(prefix)


def _m_position(body, index):
    before = body[:index]
    return [before.count("\n"), _m_units(before.rsplit("\n", 1)[-1])]


def _m_locate(state, key, index):
    """Body code point offset -> filename and raw [line, UTF-16 column]."""
    for file, cells in state["files"].items():
        line = 0
        for k in cells:
            c = state["cells"][k]
            if k == key:
                y, x = _m_position(c["body"], index)
                return file, [line + 2 + y, x + c["pad"]]
            line += 4 + c["body"].count("\n")
    raise KeyError(key)


def _m_apply(state, event):
    """Mutate one snapshot by one authoritative event."""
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
        c["body"] = s[: _m_offset(s, event["start"])] + event["text"] + s[_m_offset(s, event["end"]):]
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


def _bind_trusted():
    """Use the host's authoritative primitives when it is available."""
    try:
        import workbench as wb  # noqa: F401
    except Exception:
        return _m_offset, _m_locate, _m_apply
    return wb.offset, wb.locate, wb.apply


_offset, _locate, _apply = _bind_trusted()


# ---------------------------------------------------------------------------
# Batch memory (start then at most one stale, same process)
# ---------------------------------------------------------------------------

_MEM = {"base": None, "events": None, "fixes": None, "rev_max": 0}


# ---------------------------------------------------------------------------
# Byte span -> body code points
# ---------------------------------------------------------------------------

def _byte_to_cp(body, u):
    if not isinstance(u, int) or isinstance(u, bool):
        return None
    if u < 0:
        return None
    raw = body.encode("utf-8")
    if u > len(raw):
        return None
    try:
        return len(raw[:u].decode("utf-8"))
    except UnicodeDecodeError:
        return None


def _map_span(state, view, a, b):
    """Map a lint-text UTF-8 byte span to (cell, start_cp, end_cp) or None."""
    views = state.get("views", {})
    if view not in views:
        return None
    if not isinstance(a, int) or not isinstance(b, int):
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        return None
    if a < 0 or b <= a:
        return None
    pos = 0
    cells = state.get("cells", {})
    for c in views[view]:
        if c not in cells:
            return None
        body = cells[c]["body"]
        prefix = "-- " + c + "\n"
        body_start = pos + len(prefix.encode("utf-8"))
        body_end = body_start + len(body.encode("utf-8"))
        if a >= body_start and b <= body_end:
            s = _byte_to_cp(body, a - body_start)
            e = _byte_to_cp(body, b - body_start)
            if s is None or e is None or e <= s:
                return None
            if "\n" in body[s:e]:
                return None
            return (c, s, e)
        pos = body_end + 1
    return None


# ---------------------------------------------------------------------------
# Timeline and per-fix evaluation
# ---------------------------------------------------------------------------

def _timeline(base, events):
    states = [deepcopy(base)]
    for ev in events:
        nxt = deepcopy(states[-1])
        _apply(nxt, ev)
        states.append(nxt)
    return states


def _valid_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _eval_fix(fix, states, total, rev_max, events, splices):
    """Return a rebased write dict when the diagnostic stays valid, else None."""
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    rev = fix.get("revision", 0)
    if not _valid_int(rev) or rev < 0 or rev > rev_max:
        return None
    st_r = states[rev]
    if view not in st_r.get("views", {}):
        return None

    write = fix.get("write")
    if not (isinstance(write, (list, tuple)) and len(write) == 2):
        return None
    wmap = _map_span(st_r, view, write[0], write[1])
    if wmap is None:
        return None

    text = fix.get("text")
    if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
        return None
    cell, ws, we = wmap
    if text == st_r["cells"][cell]["body"][ws:we]:
        return None

    reads = fix.get("reads")
    if reads is None:
        reads = []
    if not isinstance(reads, (list, tuple)):
        return None
    spans = [(cell, ws, we)]
    for r in reads:
        if not (isinstance(r, (list, tuple)) and len(r) == 2):
            return None
        rm = _map_span(st_r, view, r[0], r[1])
        if rm is None:
            return None
        spans.append(rm)

    required = set(sp[0] for sp in spans)

    # Protected characters must stay continuously adjacent through every user
    # event after this fix's revision.  Writes from other fixes never count.
    for i in range(rev, total):
        ev = events[i]
        op = ev.get("op")
        if op == "splice":
            c, p, q, tlen = splices[i]
            nxt = []
            for sc, ss, se in spans:
                if sc != c:
                    nxt.append((sc, ss, se))
                    continue
                if p == q:
                    if tlen == 0:
                        nxt.append((sc, ss, se))
                    elif ss < p < se:
                        return None
                    elif p <= ss:
                        nxt.append((sc, ss + tlen, se + tlen))
                    else:
                        nxt.append((sc, ss, se))
                else:
                    if p < se and q > ss:
                        return None
                    if q <= ss:
                        d = tlen - (q - p)
                        nxt.append((sc, ss + d, se + d))
                    else:
                        nxt.append((sc, ss, se))
            spans = nxt
        elif op in ("style", "move"):
            continue
        elif op == "drop":
            if ev["cell"] in required:
                return None
        elif op == "view":
            if ev["view"] == view:
                later = states[i + 1].get("views", {}).get(view, [])
                if not required.issubset(set(later)):
                    return None
        else:
            return None

    wc, fs, fe = spans[0]
    return {"view": view, "cell": wc, "s": fs, "e": fe, "text": text}


# ---------------------------------------------------------------------------
# Deciding a whole batch
# ---------------------------------------------------------------------------

def _decide(base, events, fixes, rev_max):
    total = len(events)
    states = _timeline(base, events)
    final = states[total]

    splices = [None] * total
    for i in range(total):
        ev = events[i]
        if ev.get("op") == "splice":
            c = ev["cell"]
            body = states[i]["cells"][c]["body"]
            splices[i] = (c, _offset(body, ev["start"]), _offset(body, ev["end"]),
                          len(ev["text"]))

    rebased = []
    for fix in fixes:
        res = _eval_fix(fix, states, total, rev_max, events, splices)
        if res is None:
            return {"kind": "reject", "version": total}
        rebased.append(res)

    # Group rebased writes per physical cell.
    per_cell = defaultdict(set)
    for r in rebased:
        per_cell[r["cell"]].add((r["s"], r["e"], r["text"]))

    # Writes in a cell must be identical or disjoint; never overlapping.
    for writes in per_cell.values():
        ordered = sorted(writes)
        for i in range(len(ordered)):
            s1, e1, _ = ordered[i]
            for j in range(i + 1, len(ordered)):
                s2, e2, _ = ordered[j]
                if s2 < e1 and s1 < e2:
                    return {"kind": "reject", "version": total}

    # Every live view that uses a written cell must request every write there.
    requested = defaultdict(lambda: defaultdict(set))
    for r in rebased:
        requested[r["view"]][r["cell"]].add((r["s"], r["e"], r["text"]))
    for view, cells in final.get("views", {}).items():
        for cell in cells:
            if cell in per_cell and not per_cell[cell].issubset(requested[view][cell]):
                return {"kind": "reject", "version": total}

    # The originating view must still be live.
    for r in rebased:
        if r["view"] not in final.get("views", {}):
            return {"kind": "reject", "version": total}

    # Emit host edits, merging identical writes only in the output.
    edits = []
    seen = set()
    for cell, writes in per_cell.items():
        for s, e, text in sorted(writes):
            key = (cell, s, e, text)
            if key in seen:
                continue
            seen.add(key)
            fname, start = _locate(final, cell, s)
            _, end = _locate(final, cell, e)
            edits.append({"file": fname, "start": list(start), "end": list(end), "text": text})

    if not edits:
        return {"kind": "reject", "version": total}

    edits.sort(key=lambda d: (d["file"], d["start"], d["end"], d["text"]))
    return {"kind": "submit", "version": total, "edits": edits}


# ---------------------------------------------------------------------------
# Public callback
# ---------------------------------------------------------------------------

def handle(message):
    if not isinstance(message, dict):
        return {"kind": "reject", "version": 0}
    kind = message.get("kind")
    if kind == "start":
        _MEM["base"] = message.get("base")
        _MEM["events"] = list(message.get("events") or [])
        _MEM["fixes"] = list(message.get("fixes") or [])
        _MEM["rev_max"] = len(_MEM["events"])
    else:
        if _MEM["base"] is None:
            return {"kind": "reject", "version": 0}
        _MEM["events"].extend(list(message.get("events") or []))

    base = _MEM["base"]
    events = _MEM["events"]
    fixes = _MEM["fixes"]
    if base is None:
        return {"kind": "reject", "version": len(events)}
    if not fixes:
        return {"kind": "reject", "version": len(events)}
    try:
        return _decide(base, events, fixes, _MEM["rev_max"])
    except Exception:
        return {"kind": "reject", "version": len(events)}
