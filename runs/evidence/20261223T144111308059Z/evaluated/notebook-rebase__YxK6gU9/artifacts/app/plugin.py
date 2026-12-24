"""Safe quick-fix recovery for the Inkbook Markdown notebook editor."""

from copy import deepcopy

import workbench as wb


class _Invalid(Exception):
    pass


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_span(base, view, span, view_cache):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise _Invalid
    a, b = span
    if not (_is_int(a) and _is_int(b)):
        raise _Invalid
    if a < 0 or a >= b:
        raise _Invalid
    if not isinstance(view, str) or view not in base["views"]:
        raise _Invalid

    if view not in view_cache:
        text = wb.virtual(base, view)
        data = text.encode("utf-8")
        layout = []
        pos = 0
        for cell in base["views"][view]:
            body = base["cells"][cell]["body"]
            wrapper = "-- " + cell + "\n"
            wlen = len(wrapper.encode("utf-8"))
            bbytes = body.encode("utf-8")
            bstart = pos + wlen
            bend = bstart + len(bbytes)
            layout.append((cell, bstart, bend, bbytes))
            pos = bend + 1
        view_cache[view] = (data, layout)

    data, layout = view_cache[view]
    if b > len(data):
        raise _Invalid
    try:
        data[:a].decode("utf-8")
        data[:b].decode("utf-8")
    except UnicodeDecodeError:
        raise _Invalid

    for cell, bstart, bend, bbytes in layout:
        if bstart <= a and b <= bend:
            try:
                sub = data[a:b].decode("utf-8")
                s_char = len(bbytes[: a - bstart].decode("utf-8"))
                e_char = len(bbytes[: b - bstart].decode("utf-8"))
            except UnicodeDecodeError:
                raise _Invalid
            if not sub or "\n" in sub:
                raise _Invalid
            return cell, s_char, e_char, sub
    raise _Invalid


def _build_fix(base, fix, view_cache):
    if not isinstance(fix, dict):
        raise _Invalid
    view = fix.get("view")
    if not isinstance(view, str):
        raise _Invalid
    if "write" not in fix or "reads" not in fix or "text" not in fix:
        raise _Invalid

    wcell, ws, we, old_target = _parse_span(base, view, fix["write"], view_cache)
    text = fix["text"]
    if not isinstance(text, str) or text == "":
        raise _Invalid
    if "\n" in text or "\r" in text:
        raise _Invalid
    if text == old_target:
        raise _Invalid

    reads = fix["reads"]
    if not isinstance(reads, list):
        raise _Invalid
    read_prots = []
    required = {wcell}
    for rspan in reads:
        rcell, rs, re, _ = _parse_span(base, view, rspan, view_cache)
        read_prots.append({"cell": rcell, "base": (rs, re), "cur": [rs, re]})
        required.add(rcell)

    write_prot = {"cell": wcell, "base": (ws, we), "cur": [ws, we]}
    return {
        "view": view,
        "text": text,
        "required": required,
        "write_prot": write_prot,
        "read_prots": read_prots,
        "alive": True,
    }


def _update_protection(prot, p, q, tlen):
    """Return True if the protected original interval survives the splice."""
    l, r = prot["cur"]
    if p == q:
        if tlen == 0:
            return True
        if l < p < r:
            return False
        if p <= l:
            prot["cur"] = [l + tlen, r + tlen]
        return True

    # Replacement / deletion of [p, q), q > p.
    if p < r and q > l:
        return False
    if q <= l:
        delta = tlen - (q - p)
        prot["cur"] = [l + delta, r + delta]
    return True


def _reject(version):
    return {"kind": "reject", "version": version}


def _evaluate(base, events, fix_messages):
    version = len(events)
    view_cache = {}
    fixes = []
    try:
        for fm in fix_messages:
            fixes.append(_build_fix(base, fm, view_cache))
    except _Invalid:
        return _reject(version)

    protections = []
    for idx, fix in enumerate(fixes):
        protections.append((idx, fix["write_prot"]))
        for rp in fix["read_prots"]:
            protections.append((idx, rp))

    current = deepcopy(base)
    try:
        for event in events:
            kind = event.get("op")
            if kind == "splice":
                cell = event["cell"]
                body = current["cells"][cell]["body"]
                p = wb.offset(body, event["start"])
                q = wb.offset(body, event["end"])
                tlen = len(event["text"])
                for idx, prot in protections:
                    if not fixes[idx]["alive"]:
                        continue
                    if prot["cell"] != cell:
                        continue
                    if not _update_protection(prot, p, q, tlen):
                        fixes[idx]["alive"] = False

            wb.apply(current, event)

            for fix in fixes:
                if fix["alive"]:
                    cells_now = current["views"].get(fix["view"])
                    if cells_now is None or any(
                        req not in cells_now for req in fix["required"]
                    ):
                        fix["alive"] = False
    except Exception:
        return _reject(version)

    if any(not fix["alive"] for fix in fixes):
        return _reject(version)

    # Build and validate canonical write requests.
    by_cell = {}
    for fix in fixes:
        prot = fix["write_prot"]
        cell = prot["cell"]
        l, r = prot["cur"]
        body_len = len(current["cells"][cell]["body"])
        if not (0 <= l < r <= body_len):
            return _reject(version)
        by_cell.setdefault(cell, []).append(
            {
                "view": fix["view"],
                "l": l,
                "r": r,
                "text": fix["text"],
            }
        )

    canonical = []
    for cell, reqs in by_cell.items():
        spans = {}
        for req in reqs:
            key = (req["l"], req["r"])
            entry = spans.setdefault(key, {"texts": set(), "views": set()})
            entry["texts"].add(req["text"])
            entry["views"].add(req["view"])

        using = {
            view
            for view, ids in current["views"].items()
            if cell in ids
        }

        for (l, r), entry in spans.items():
            if len(entry["texts"]) != 1:
                return _reject(version)
            if entry["views"] != using:
                return _reject(version)
            for (l2, r2) in spans:
                if (l2, r2) == (l, r):
                    continue
                if not (r <= l2 or r2 <= l):
                    return _reject(version)
            canonical.append((cell, l, r, next(iter(entry["texts"]))))

    edits = []
    try:
        for cell, l, r, text in canonical:
            file_a, start = wb.locate(current, cell, l)
            file_b, end = wb.locate(current, cell, r)
            if file_a != file_b or start[0] != end[0]:
                return _reject(version)
            edits.append(
                {
                    "file": file_a,
                    "start": start,
                    "end": end,
                    "text": text,
                }
            )
    except Exception:
        return _reject(version)

    edits.sort(
        key=lambda e: (e["file"], e["start"][0], e["start"][1]),
        reverse=True,
    )
    return {"kind": "submit", "version": version, "edits": edits}


_context = None


def handle(message):
    global _context
    kind = message.get("kind") if isinstance(message, dict) else None
    if kind == "start":
        base = deepcopy(message["base"])
        events = list(message["events"])
        fixes = deepcopy(message["fixes"])
        _context = {"base": base, "events": events, "fixes": fixes}
        return _evaluate(base, events, fixes)
    if kind == "stale":
        if _context is None:
            evs = message.get("events", [])
            return _reject(len(evs) if isinstance(evs, list) else 0)
        _context["events"] = list(_context["events"]) + list(message.get("events", []))
        return _evaluate(
            _context["base"], _context["events"], _context["fixes"]
        )
    return _reject(0)
