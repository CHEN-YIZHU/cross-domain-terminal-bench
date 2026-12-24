"""Safe batch quick-fix planner for Inkbook."""

import bisect
from copy import deepcopy

import workbench as wb


class _Span:
    __slots__ = ("cell", "p", "q", "alive", "orig")

    def __init__(self, cell, p, q, orig):
        self.cell = cell
        self.p = p
        self.q = q
        self.alive = True
        self.orig = orig


class _Fix:
    __slots__ = ("view", "text", "required", "spans", "write", "expired")

    def __init__(self, view, text, required, spans, write):
        self.view = view
        self.text = text
        self.required = required
        self.spans = spans
        self.write = write
        self.expired = False


_BATCH = None


def _utf8_prefix(s):
    pref = [0]
    acc = 0
    append = pref.append
    for ch in s:
        o = ord(ch)
        if o < 0x80:
            acc += 1
        elif o < 0x800:
            acc += 2
        elif o < 0x10000:
            acc += 3
        else:
            acc += 4
        append(acc)
    return pref


def _plan(base, events, fixes):
    prefix_cache = {}
    view_cache = {}

    def get_prefix(cid):
        pref = prefix_cache.get(cid)
        if pref is None:
            pref = _utf8_prefix(base["cells"][cid]["body"])
            prefix_cache[cid] = pref
        return pref

    def get_view_info(view):
        info = view_cache.get(view)
        if info is None:
            cells = base["views"][view]
            segs = []
            pos = 0
            for cid in cells:
                wrap_len = len(("-- " + cid + "\n").encode("utf-8"))
                bstart = pos + wrap_len
                bend = bstart + len(base["cells"][cid]["body"].encode("utf-8"))
                segs.append((cid, bstart, bend))
                pos = bend + 1
            starts = [seg[1] for seg in segs]
            info = (cells, segs, starts, pos)
            view_cache[view] = info
        return info

    def parse_span(view, point):
        try:
            a = point[0]
            b = point[1]
        except Exception:
            return None
        if (
            not isinstance(a, int)
            or isinstance(a, bool)
            or not isinstance(b, int)
            or isinstance(b, bool)
        ):
            return None
        cells, segs, starts, total = get_view_info(view)
        if a < 0 or b <= a or b > total:
            return None
        idx = bisect.bisect_right(starts, a) - 1
        if idx < 0:
            return None
        cid, bs, be = segs[idx]
        if a < bs or b > be:
            return None
        ba = a - bs
        bb = b - bs
        pref = get_prefix(cid)
        cs = bisect.bisect_left(pref, ba)
        if cs >= len(pref) or pref[cs] != ba:
            return None
        ce = bisect.bisect_left(pref, bb)
        if ce >= len(pref) or pref[ce] != bb:
            return None
        if cs >= ce:
            return None
        body = base["cells"][cid]["body"]
        if body.find("\n", cs, ce) != -1:
            return None
        return cid, cs, ce

    fix_objs = []
    spans_by_cell = {}

    for fix in fixes:
        try:
            view = fix["view"]
            text = fix["text"]
            write_pt = fix["write"]
            reads = fix["reads"]
        except Exception:
            return None
        if view not in base["views"]:
            return None
        if not isinstance(text, str) or text == "" or "\n" in text or "\r" in text:
            return None
        cells = get_view_info(view)[0]
        parsed_write = parse_span(view, write_pt)
        if parsed_write is None:
            return None
        cid, cs, ce = parsed_write
        body = base["cells"][cid]["body"]
        if text == body[cs:ce]:
            return None
        wspan = _Span(cid, cs, ce, body[cs:ce])
        spans = [wspan]
        spans_by_cell.setdefault(cid, []).append(wspan)
        if not isinstance(reads, list):
            return None
        for rd in reads:
            parsed = parse_span(view, rd)
            if parsed is None:
                return None
            cid2, cs2, ce2 = parsed
            body2 = base["cells"][cid2]["body"]
            sp = _Span(cid2, cs2, ce2, body2[cs2:ce2])
            spans.append(sp)
            spans_by_cell.setdefault(cid2, []).append(sp)
        fix_objs.append(_Fix(view, text, list(cells), spans, wspan))

    current = deepcopy(base)

    for event in events:
        op = event.get("op")
        if op == "splice":
            k = event["cell"]
            old_body = current["cells"][k]["body"]
            s = wb.offset(old_body, event["start"])
            e = wb.offset(old_body, event["end"])
            txt = event["text"]
            ln = len(txt)
            delta = ln - (e - s)
            slist = spans_by_cell.get(k)
            if slist:
                if s == e:
                    if ln != 0:
                        for sp in slist:
                            if not sp.alive:
                                continue
                            p, q = sp.p, sp.q
                            if p < s < q:
                                sp.alive = False
                            elif s <= p:
                                sp.p = p + ln
                                sp.q = q + ln
                else:
                    for sp in slist:
                        if not sp.alive:
                            continue
                        p, q = sp.p, sp.q
                        if s < q and e > p:
                            sp.alive = False
                        elif e <= p:
                            sp.p = p + delta
                            sp.q = q + delta
            wb.apply(current, event)
        elif op == "drop":
            k = event["cell"]
            slist = spans_by_cell.get(k)
            if slist:
                for sp in slist:
                    sp.alive = False
            wb.apply(current, event)
        elif op == "style" or op == "move":
            wb.apply(current, event)
        elif op == "view":
            wb.apply(current, event)
        else:
            return None

        if op == "view" or op == "drop":
            view_sets = {name: set(ids) for name, ids in current["views"].items()}
            for fo in fix_objs:
                if fo.expired:
                    continue
                vs = view_sets.get(fo.view)
                if vs is None:
                    fo.expired = True
                else:
                    for c in fo.required:
                        if c not in vs:
                            fo.expired = True
                            break

    for fo in fix_objs:
        if fo.expired:
            return None
        view_cells = current["views"].get(fo.view)
        if view_cells is None:
            return None
        vs = set(view_cells)
        for c in fo.required:
            if c not in vs:
                return None
        for sp in fo.spans:
            if not sp.alive:
                return None
            cell_obj = current["cells"].get(sp.cell)
            if cell_obj is None:
                return None
            body = cell_obj["body"]
            if sp.p < 0 or sp.q > len(body) or sp.p >= sp.q:
                return None
            if body[sp.p:sp.q] != sp.orig:
                return None

    writes = {}
    for fo in fix_objs:
        w = fo.write
        key = (w.cell, w.p, w.q)
        old = writes.get(key)
        if old is None:
            writes[key] = fo.text
        elif old != fo.text:
            return None

    by_cell = {}
    for cid, p, q in writes:
        by_cell.setdefault(cid, []).append((p, q))
    for arr in by_cell.values():
        if len(arr) < 2:
            continue
        arr.sort()
        n = len(arr)
        for i in range(n):
            p1, q1 = arr[i]
            for j in range(i + 1, n):
                p2, q2 = arr[j]
                if p2 >= q1:
                    break
                return None

    cell_views = {}
    for vname, ids in current["views"].items():
        for cid in ids:
            cell_views.setdefault(cid, set()).add(vname)

    view_reqs = {}
    for fo in fix_objs:
        w = fo.write
        view_reqs.setdefault(fo.view, set()).add(
            (w.cell, w.p, w.q, fo.text)
        )

    for key, text in writes.items():
        cid, p, q = key
        req = (cid, p, q, text)
        using = cell_views.get(cid)
        if using is None:
            return None
        for vname in using:
            if req not in view_reqs.get(vname, ()):
                return None

    edits = []
    for key, text in writes.items():
        cid, p, q = key
        file1, start = wb.locate(current, cid, p)
        file2, end = wb.locate(current, cid, q)
        if file1 != file2:
            return None
        if start[0] != end[0]:
            return None
        if start[1] >= end[1]:
            return None
        edits.append(
            {
                "file": file1,
                "start": [int(start[0]), int(start[1])],
                "end": [int(end[0]), int(end[1])],
                "text": text,
            }
        )

    edits.sort(key=lambda e: (-e["start"][0], -e["start"][1], e["file"]))
    return edits


def _evaluate(batch):
    base = batch["base"]
    events = batch["events"]
    fixes = batch["fixes"]
    version = len(events)
    edits = _plan(base, events, fixes)
    if edits is None:
        return {"kind": "reject", "version": version}
    return {"kind": "submit", "version": version, "edits": edits}


def handle(message):
    global _BATCH
    kind = message.get("kind")
    if kind == "start":
        _BATCH = {
            "base": message["base"],
            "events": list(message["events"]),
            "fixes": message["fixes"],
        }
        return _evaluate(_BATCH)
    if kind == "stale":
        if _BATCH is None:
            return {"kind": "reject", "version": len(message.get("events", []))}
        _BATCH["events"] = list(_BATCH["events"]) + list(message.get("events", []))
        return _evaluate(_BATCH)
    if _BATCH is None:
        return {"kind": "reject", "version": 0}
    return _evaluate(_BATCH)
