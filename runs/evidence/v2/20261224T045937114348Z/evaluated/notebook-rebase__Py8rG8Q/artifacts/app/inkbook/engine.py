"""Protocol evaluation for one editor batch."""

from copy import deepcopy

from .wbcompat import wb

_INT = int


def _is_int(value):
    return isinstance(value, _INT) and not isinstance(value, bool)


def _reject(version):
    return {"kind": "reject", "version": version}


def _view_infos(state, view_cells):
    """Describe each virtual cell body by its UTF-8 byte span in the lint text."""
    infos = []
    pos = 0
    for cid in view_cells:
        cell = state["cells"][cid]
        prefix = ("-- " + cid + "\n").encode("utf-8")
        body = cell["body"]
        body_bytes = body.encode("utf-8")
        start = pos + len(prefix)
        end = start + len(body_bytes)
        infos.append((cid, start, end, body, body_bytes))
        pos = end + 1  # the LF that workbench.virtual appends after the body
    return infos, pos


def _is_continuation(byte):
    return (byte & 0xC0) == 0x80


def _parse_span(infos, total_bytes, span):
    """Resolve a UTF-8 byte span into (cell, char_start, char_end, text)."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span
    if not _is_int(a) or not _is_int(b):
        return None
    if a < 0 or b > total_bytes or a >= b:
        return None
    for cid, start, end, body, body_bytes in infos:
        if start <= a and b <= end:
            ab = a - start
            bb = b - start
            nbytes = len(body_bytes)
            if ab > 0 and _is_continuation(body_bytes[ab]):
                return None
            if bb < nbytes and _is_continuation(body_bytes[bb]):
                return None
            try:
                target = body_bytes[ab:bb].decode("utf-8")
            except Exception:
                return None
            if not target:
                return None
            if "\n" in target or "\r" in target:
                return None
            try:
                char_start = len(body_bytes[:ab].decode("utf-8"))
            except Exception:
                return None
            char_end = char_start + len(target)
            if char_start >= char_end or char_end > len(body):
                return None
            return (cid, char_start, char_end, target)
    return None


def _splice_offsets(event, body_before):
    text = event.get("text")
    if not isinstance(text, str):
        return None
    try:
        s = wb.offset(body_before, event["start"])
        e = wb.offset(body_before, event["end"])
    except Exception:
        return None
    if s < 0 or e < s or e > len(body_before):
        return None
    return s, e, len(text)


def _protect_against_splice(ranges, body_before, event):
    """Advance protected ranges through one user splice; False if it breaks them."""
    offsets = _splice_offsets(event, body_before)
    if offsets is None:
        return False
    s, e, ins_len = offsets
    for rg in ranges:
        p, q = rg[1], rg[2]
        lo = s if s > p else p
        hi = e if e < q else q
        if lo < hi:
            return False  # protected characters deleted or overwritten
        if s == e and p < s < q:
            return False  # insertion strictly inside protected text
        if e <= p:
            shift = ins_len - (e - s)
            rg[1] = p + shift
            rg[2] = q + shift
        elif s >= q:
            continue
        else:
            return False
    return True


def _open_fix(fix, state, version):
    """Validate a fix at its own revision and build its protection ranges."""
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    rev = fix.get("revision", 0)
    if not _is_int(rev) or rev < 0 or rev > version:
        return None
    views_r = state.get("views")
    if not isinstance(views_r, dict) or not isinstance(view, str):
        return None
    if view not in views_r:
        return None
    view_cells = views_r[view]
    if not isinstance(view_cells, list):
        return None
    infos, total_bytes = _view_infos(state, view_cells)

    write = _parse_span(infos, total_bytes, fix.get("write"))
    if write is None:
        return None

    reads_field = fix.get("reads", [])
    if not isinstance(reads_field, list):
        return None
    reads = []
    for span in reads_field:
        parsed = _parse_span(infos, total_bytes, span)
        if parsed is None:
            return None
        reads.append(parsed)

    text = fix.get("text")
    if not isinstance(text, str) or not text:
        return None
    if "\n" in text or "\r" in text:
        return None
    if text == write[3]:
        return None

    # Ranges are [cell, start, end, original_text]; index 0 is always the write.
    ranges = [[write[0], write[1], write[2], write[3]]]
    for r in reads:
        ranges.append([r[0], r[1], r[2], r[3]])
    required = frozenset(rg[0] for rg in ranges)

    return {
        "view": view,
        "cell": write[0],
        "text": text,
        "ranges": ranges,
        "required": required,
    }


def evaluate(base, events, fixes):
    version = len(events)
    try:
        if not isinstance(events, list) or not isinstance(fixes, list):
            return _reject(version)

        by_revision = {}
        for fix in fixes:
            if not isinstance(fix, dict):
                return _reject(version)
            rev = fix.get("revision", 0)
            if not _is_int(rev) or rev < 0 or rev > version:
                return _reject(version)
            by_revision.setdefault(rev, []).append(fix)

        state = deepcopy(base)
        active = []

        for rev in range(version + 1):
            for fix in by_revision.get(rev, ()):
                rec = _open_fix(fix, state, version)
                if rec is None:
                    return _reject(version)
                active.append(rec)
            if rev == version:
                break

            event = events[rev]
            if not isinstance(event, dict):
                return _reject(version)
            if event.get("op") == "splice":
                cell = event.get("cell")
                touched = {}
                for rec in active:
                    if cell in rec["required"]:
                        if cell not in touched:
                            try:
                                touched[cell] = state["cells"][cell]["body"]
                            except Exception:
                                return _reject(version)
                        relevant = [rg for rg in rec["ranges"] if rg[0] == cell]
                        if not _protect_against_splice(
                            relevant, touched[cell], event
                        ):
                            return _reject(version)

            nxt = deepcopy(state)
            wb.apply(nxt, event)
            state = nxt

            views_after = state.get("views")
            if not isinstance(views_after, dict):
                return _reject(version)
            for rec in active:
                cells_after = views_after.get(rec["view"])
                if not cells_after:
                    return _reject(version)
                if not rec["required"].issubset(cells_after):
                    return _reject(version)

        # Confirm the protected text is still the same text in the final state.
        final_cells = state["cells"]
        for rec in active:
            for rg in rec["ranges"]:
                cell = final_cells.get(rg[0])
                if cell is None:
                    return _reject(version)
                if cell["body"][rg[1] : rg[2]] != rg[3]:
                    return _reject(version)
            rec["start"] = rec["ranges"][0][1]
            rec["end"] = rec["ranges"][0][2]

        # Rebase every write onto the latest physical cell body.
        raw_by_cell = {}
        for rec in active:
            raw_by_cell.setdefault(rec["cell"], []).append(
                (rec["start"], rec["end"], rec["text"])
            )

        distinct_by_cell = {}
        for cell, items in raw_by_cell.items():
            unique = []
            for p, q, text in items:
                duplicate = False
                for up, uq, utext in unique:
                    if p == up and q == uq:
                        if text != utext:
                            return _reject(version)
                        duplicate = True
                        break
                    if (p if p > up else up) < (q if q < uq else uq):
                        return _reject(version)
                if not duplicate:
                    unique.append((p, q, text))
            distinct_by_cell[cell] = unique

        requests = {}
        for rec in active:
            key = (rec["view"], rec["cell"])
            requests.setdefault(key, set()).add(
                (rec["start"], rec["end"], rec["text"])
            )

        cell_views = {}
        for vname, vcells in state.get("views", {}).items():
            for cid in vcells:
                cell_views.setdefault(cid, set()).add(vname)

        for cell, unique in distinct_by_cell.items():
            users = cell_views.get(cell, set())
            for p, q, text in unique:
                target = (p, q, text)
                for vname in users:
                    if target not in requests.get((vname, cell), set()):
                        return _reject(version)

        edits = []
        for cell, unique in distinct_by_cell.items():
            for p, q, text in unique:
                file_name, start = wb.locate(state, cell, p)
                end_file, end = wb.locate(state, cell, q)
                if file_name != end_file:
                    return _reject(version)
                edits.append(
                    {
                        "file": file_name,
                        "start": [start[0], start[1]],
                        "end": [end[0], end[1]],
                        "text": text,
                    }
                )

        if not edits:
            return _reject(version)

        # Right-to-left within each physical file.
        edits.sort(key=lambda e: (e["file"], -e["start"][0], -e["start"][1]))
        return {"kind": "submit", "version": version, "edits": edits}
    except Exception:
        return _reject(version)
