"""Safe quick-fix repair plugin for Inkbook."""

from copy import deepcopy
import workbench as wb


_session = None


def _reject(version):
    return {"kind": "reject", "version": version}


def _build_cell_maps(base):
    maps = {}
    for cid, cell in base["cells"].items():
        body = cell["body"]
        pm = {0: 0}
        b = 0
        for i, ch in enumerate(body):
            b += len(ch.encode("utf-8"))
            pm[b] = i + 1
        maps[cid] = pm
    return maps


class _ViewIndex:
    __slots__ = ("total", "segments")

    def __init__(self, base, view, cell_maps):
        segments = []
        pos = 0
        for cid in base["views"][view]:
            header = "-- " + cid + "\n"
            body = base["cells"][cid]["body"]
            pos += len(header.encode("utf-8"))
            start = pos
            end = start + len(body.encode("utf-8"))
            pos = end + 1
            segments.append((cid, start, end, body, cell_maps[cid]))
        self.total = pos
        self.segments = segments


def _map_span(index, span):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span
    if type(a) is not int or type(b) is not int:
        return None
    if a < 0 or a >= b or b > index.total:
        return None
    for cid, start, end, body, pm in index.segments:
        if a >= start and b <= end:
            cs = pm.get(a - start)
            ce = pm.get(b - start)
            if cs is None or ce is None or cs >= ce:
                return None
            target = body[cs:ce]
            if "\n" in target:
                return None
            return cid, cs, ce, target
        if a < start:
            return None
    return None


def _prepare(base, fixes):
    if not isinstance(fixes, (list, tuple)):
        return None
    cell_maps = _build_cell_maps(base)
    indexes = {}
    prepared = []
    for fix in fixes:
        if not isinstance(fix, dict):
            return None
        view = fix.get("view")
        if not isinstance(view, str) or view not in base["views"]:
            return None
        index = indexes.get(view)
        if index is None:
            index = _ViewIndex(base, view, cell_maps)
            indexes[view] = index
        wm = _map_span(index, fix.get("write"))
        if wm is None:
            return None
        cw, us, vs, old = wm
        text = fix.get("text")
        if (not isinstance(text, str) or not text or "\n" in text or "\r" in text
                or text == old):
            return None
        reads = fix.get("reads")
        if not isinstance(reads, (list, tuple)):
            return None
        rlist = []
        for r in reads:
            rm = _map_span(index, r)
            if rm is None:
                return None
            rc, rs, re, _ = rm
            rlist.append({"cell": rc, "p": rs, "q": re, "ok": True, "fx": None})
        wspan = {"cell": cw, "p": us, "q": vs, "ok": True, "fx": None, "text": text}
        fx = {
            "view": view,
            "required": set(base["views"][view]),
            "write": wspan,
            "reads": rlist,
            "alive": True,
        }
        wspan["fx"] = fx
        for r in rlist:
            r["fx"] = fx
        prepared.append(fx)
    return prepared


def _evaluate(base, events, fixes):
    version = len(events)
    prepared = _prepare(base, fixes)
    if prepared is None:
        return _reject(version)

    cell_spans = {}
    for fx in prepared:
        for span in [fx["write"]] + fx["reads"]:
            cell_spans.setdefault(span["cell"], []).append(span)

    state = deepcopy(base)
    for event in events:
        op = event["op"]
        if op == "splice":
            k = event["cell"]
            body = state["cells"][k]["body"]
            a = wb.offset(body, event["start"])
            b = wb.offset(body, event["end"])
            t = event["text"]
            length = len(t)
            for span in cell_spans.get(k, ()):
                fx = span["fx"]
                if not fx["alive"] or not span["ok"]:
                    continue
                p = span["p"]
                q = span["q"]
                if a == b:
                    if length == 0:
                        continue
                    if p < a < q:
                        span["ok"] = False
                        fx["alive"] = False
                        continue
                    if a <= p:
                        span["p"] = p + length
                        span["q"] = q + length
                else:
                    if not (b <= p or a >= q):
                        span["ok"] = False
                        fx["alive"] = False
                        continue
                    if b <= p:
                        delta = length - (b - a)
                        span["p"] = p + delta
                        span["q"] = q + delta
        wb.apply(state, event)
        if op == "drop":
            k = event["cell"]
            for span in cell_spans.get(k, ()):
                fx = span["fx"]
                if fx["alive"]:
                    span["ok"] = False
                    fx["alive"] = False
        for fx in prepared:
            if not fx["alive"]:
                continue
            current = state["views"].get(fx["view"])
            if current is None or not fx["required"].issubset(current):
                fx["alive"] = False
        for fx in prepared:
            if not fx["alive"]:
                return _reject(version)

    merged = {}
    view_reqs = {}
    for fx in prepared:
        w = fx["write"]
        key = (w["cell"], w["p"], w["q"], w["text"])
        merged[key] = {
            "cell": w["cell"],
            "p": w["p"],
            "q": w["q"],
            "text": w["text"],
        }
        view_reqs.setdefault(fx["view"], set()).add(key)

    by_cell = {}
    for key, w in merged.items():
        by_cell.setdefault(w["cell"], []).append(w)
    for writes in by_cell.values():
        writes = sorted(writes, key=lambda w: (w["p"], w["q"]))
        max_q = -1
        for w in writes:
            if w["p"] < max_q:
                return _reject(version)
            if w["q"] > max_q:
                max_q = w["q"]

    for key, w in merged.items():
        cell = w["cell"]
        for vname, cells in state["views"].items():
            if cell in cells:
                reqs = view_reqs.get(vname)
                if not reqs or key not in reqs:
                    return _reject(version)

    for vname, reqs in view_reqs.items():
        cells = state["views"].get(vname)
        if cells is None:
            return _reject(version)
        cell_set = set(cells)
        for key in reqs:
            if key[0] not in cell_set:
                return _reject(version)

    edits = []
    for key, w in merged.items():
        cid = w["cell"]
        file, start = wb.locate(state, cid, w["p"])
        _, end = wb.locate(state, cid, w["q"])
        if start[0] != end[0]:
            return _reject(version)
        edits.append({
            "file": file,
            "start": start,
            "end": end,
            "text": w["text"],
        })
    edits.sort(key=lambda e: (e["file"], -e["start"][0], -e["start"][1]))
    return {"kind": "submit", "version": version, "edits": edits}


def handle(message):
    global _session
    kind = message.get("kind") if isinstance(message, dict) else None
    if kind == "start":
        base = deepcopy(message["base"])
        events = deepcopy(message["events"])
        fixes = deepcopy(message["fixes"])
        _session = {"base": base, "events": events, "fixes": fixes}
        return _evaluate(base, events, fixes)
    if kind == "stale":
        if _session is None:
            events = message.get("events", [])
            return {"kind": "reject", "version": len(events)}
        _session["events"].extend(deepcopy(message.get("events", [])))
        return _evaluate(_session["base"], _session["events"], _session["fixes"])
    return {"kind": "reject", "version": 0}
