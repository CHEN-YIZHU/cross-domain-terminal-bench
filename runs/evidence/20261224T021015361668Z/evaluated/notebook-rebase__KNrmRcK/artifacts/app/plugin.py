"""Recover safe quick fixes for Inkbook.

The plugin replays the complete user history from the base snapshot, keeps
track of every diagnostic's protected source characters and view membership,
and only proposes a batch of physical Markdown edits when every fix is still
valid and every affected view agrees on the replacement.
"""

import copy

import workbench as wb


_SESSION = None


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_span(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    a, b = value
    if not _is_int(a) or not _is_int(b):
        return None
    if a < 0 or b <= a:
        return None
    return (a, b)


def _parse_fix(fix):
    if not isinstance(fix, dict):
        return None
    view = fix.get("view")
    if not isinstance(view, str):
        return None
    text = fix.get("text")
    if not isinstance(text, str) or text == "":
        return None
    if "\n" in text or "\r" in text:
        return None
    write = _parse_span(fix.get("write"))
    if write is None:
        return None
    raw_reads = fix.get("reads")
    if not isinstance(raw_reads, (list, tuple)):
        return None
    reads = []
    for item in raw_reads:
        span = _parse_span(item)
        if span is None:
            return None
        reads.append(span)
    return {
        "view": view,
        "text": text,
        "write_raw": write,
        "reads_raw": reads,
    }


def _byte_offsets_to_chars(raw_bytes, offsets):
    """Map UTF-8 byte offsets to code-point offsets, rejecting mid-char cuts."""
    result = {}
    offsets = sorted(set(offsets))
    total = len(raw_bytes)
    previous_byte = 0
    char_count = 0
    for offset in offsets:
        if offset < 0 or offset > total or offset < previous_byte:
            return None
        if offset == previous_byte:
            result[offset] = char_count
            continue
        chunk = raw_bytes[previous_byte:offset]
        try:
            decoded = chunk.decode("utf-8")
        except UnicodeDecodeError:
            return None
        char_count += len(decoded)
        result[offset] = char_count
        previous_byte = offset
    return result


def _map_span(vt, byte_map, segments, raw_span):
    start_byte, end_byte = raw_span
    if start_byte not in byte_map or end_byte not in byte_map:
        return None
    start = byte_map[start_byte]
    end = byte_map[end_byte]
    if end <= start:
        return None
    chosen = None
    for body_start, body_end, cell_id in segments:
        if body_start <= start and end <= body_end:
            chosen = (body_start, body_end, cell_id)
            # If a view accidentally contains a cell more than once, this
            # occurrence is the one containing the span; its body coordinates
            # are identical anyway.
            break
    if chosen is None:
        return None
    body_start, _body_end, cell_id = chosen
    if "\n" in vt[start:end]:
        return None
    return cell_id, start - body_start, end - body_start


def _prepare_fixes(base, fixes):
    """Validate base spans and annotate fixes with body-relative intervals."""
    if not isinstance(base, dict) or not isinstance(fixes, (list, tuple)):
        return None
    if not isinstance(base.get("cells"), dict) or not isinstance(base.get("views"), dict):
        return None

    parsed = []
    for fix in fixes:
        item = _parse_fix(fix)
        if item is None:
            return None
        if item["view"] not in base["views"]:
            return None
        parsed.append(item)

    # Group the initial validation/mapping work by base view so that only one
    # expanded virtual document is materialised at a time.
    by_view = {}
    for index, item in enumerate(parsed):
        by_view.setdefault(item["view"], []).append(index)

    for view, indices in by_view.items():
        view_cells = base["views"][view]
        if not isinstance(view_cells, (list, tuple)):
            return None

        parts = []
        segments = []
        cursor = 0
        for cell_id in view_cells:
            if cell_id not in base["cells"]:
                return None
            cell = base["cells"][cell_id]
            if not isinstance(cell, dict) or not isinstance(cell.get("body"), str):
                return None
            header = "-- " + cell_id + "\n"
            parts.append(header)
            cursor += len(header)
            body = cell["body"]
            body_start = cursor
            body_end = body_start + len(body)
            segments.append((body_start, body_end, cell_id))
            parts.append(body)
            cursor = body_end
            parts.append("\n")
            cursor += 1

        vt = "".join(parts)
        raw_bytes = vt.encode("utf-8")

        offsets = []
        for index in indices:
            item = parsed[index]
            a, b = item["write_raw"]
            offsets.extend((a, b))
            for c, d in item["reads_raw"]:
                offsets.extend((c, d))

        # Check bounds before decoding chunks.
        total_bytes = len(raw_bytes)
        for offset in offsets:
            if offset < 0 or offset > total_bytes:
                return None

        byte_map = _byte_offsets_to_chars(raw_bytes, offsets)
        if byte_map is None:
            return None

        for index in indices:
            item = parsed[index]
            write_map = _map_span(vt, byte_map, segments, item["write_raw"])
            if write_map is None:
                return None
            write_cell, write_start, write_end = write_map
            old_target = vt[byte_map[item["write_raw"][0]] : byte_map[item["write_raw"][1]]]
            if item["text"] == old_target:
                return None

            read_maps = []
            for raw_span in item["reads_raw"]:
                mapped = _map_span(vt, byte_map, segments, raw_span)
                if mapped is None:
                    return None
                read_maps.append(mapped)

            required = {write_cell}
            for read_cell, _s, _e in read_maps:
                required.add(read_cell)

            item["write_cell"] = write_cell
            item["write_start"] = write_start
            item["write_end"] = write_end
            item["write_old"] = old_target
            item["reads"] = [
                (cell_id, start, end) for cell_id, start, end in read_maps
            ]
            item["required"] = required

    return parsed


def _replay(base, events, metas):
    """Replay user events while tracking protected intervals and view life."""
    try:
        state = copy.deepcopy(base)
    except Exception:
        return None

    tracks = []
    cell_intervals = {}
    view_fixes = {}
    required_cell_fixes = {}

    for index, meta in enumerate(metas):
        write_interval = [meta["write_start"], meta["write_end"]]
        read_intervals = [
            [start, end] for _cell, start, end in meta["reads"]
        ]
        track = {
            "meta": meta,
            "alive": True,
            "write": write_interval,
            "reads": read_intervals,
        }
        tracks.append(track)
        cell_intervals.setdefault(meta["write_cell"], []).append(
            (index, write_interval)
        )
        for (cell_id, _start, _end), interval in zip(meta["reads"], read_intervals):
            cell_intervals.setdefault(cell_id, []).append((index, interval))
        view_fixes.setdefault(meta["view"], []).append(index)
        for cell_id in meta["required"]:
            required_cell_fixes.setdefault(cell_id, []).append(index)

    for event in events:
        if not isinstance(event, dict):
            return None
        op = event.get("op")

        if op == "splice":
            cell_id = event.get("cell")
            if cell_id not in state.get("cells", {}):
                return None
            cell = state["cells"][cell_id]
            body = cell.get("body")
            if not isinstance(body, str):
                return None
            try:
                start = wb.offset(body, event["start"])
                end = wb.offset(body, event["end"])
            except Exception:
                return None
            if start < 0 or end < start or end > len(body):
                return None
            inserted = event.get("text")
            if not isinstance(inserted, str):
                return None
            inserted_len = len(inserted)

            for index, interval in cell_intervals.get(cell_id, ()):
                track = tracks[index]
                if not track["alive"]:
                    continue
                a, b = interval[0], interval[1]
                if start == end:
                    if inserted_len == 0:
                        continue
                    if a < start < b:
                        track["alive"] = False
                    elif start <= a:
                        interval[0] = a + inserted_len
                        interval[1] = b + inserted_len
                    # start >= b: insertion at/after the right edge.
                else:
                    if start < b and end > a:
                        track["alive"] = False
                    elif end <= a:
                        delta = inserted_len - (end - start)
                        interval[0] = a + delta
                        interval[1] = b + delta
                    # start >= b: edit entirely after the protected range.

            try:
                wb.apply(state, event)
            except Exception:
                return None

        elif op == "view":
            view = event.get("view")
            cells = event.get("cells")
            if not isinstance(cells, (list, tuple)):
                return None
            cell_set = set(cells)
            for index in view_fixes.get(view, ()):
                track = tracks[index]
                if track["alive"]:
                    if not track["meta"]["required"].issubset(cell_set):
                        track["alive"] = False
            try:
                wb.apply(state, event)
            except Exception:
                return None

        elif op == "drop":
            cell_id = event.get("cell")
            for index in required_cell_fixes.get(cell_id, ()):
                tracks[index]["alive"] = False
            try:
                wb.apply(state, event)
            except Exception:
                return None

        elif op in ("move", "style"):
            try:
                wb.apply(state, event)
            except Exception:
                return None

        else:
            return None

    return state, tracks


def _build_edits(base, events, fixes):
    metas = _prepare_fixes(base, fixes)
    if metas is None:
        return None
    replayed = _replay(base, events, metas)
    if replayed is None:
        return None
    state, tracks = replayed

    if any(not track["alive"] for track in tracks):
        return None

    cells = state.get("cells", {})
    views = state.get("views", {})
    if not isinstance(views, dict):
        return None

    # Collect every physical write request.  Requests are grouped by cell and
    # by the current interval holding the protected source characters.
    by_cell = {}
    for track in tracks:
        meta = track["meta"]
        cell_id = meta["write_cell"]
        a, b = track["write"]
        if cell_id not in cells:
            return None
        body = cells[cell_id].get("body")
        if not isinstance(body, str) or a < 0 or b > len(body) or a >= b:
            return None
        if body[a:b] != meta["write_old"]:
            return None

        # The diagnostic's view must still exist and still contain the cell.
        view_cells = views.get(meta["view"])
        if not isinstance(view_cells, (list, tuple)) or cell_id not in view_cells:
            return None
        if not meta["required"].issubset(set(view_cells)):
            return None

        by_cell.setdefault(cell_id, []).append(
            (a, b, meta["text"], meta["view"])
        )

    merged_by_cell = {}
    edits = []

    for cell_id, requests in by_cell.items():
        span_texts = {}
        view_requests = {}
        for a, b, text, view in requests:
            key = (a, b)
            old_text = span_texts.get(key)
            if old_text is not None and old_text != text:
                return None
            span_texts[key] = text
            view_requests.setdefault((view, cell_id), set()).add((a, b, text))

        items = sorted((a, b, text) for (a, b), text in span_texts.items())

        # Reject non-identical overlapping write spans.  The list is sorted by
        # start, so any later item overlapping the current one is at most b1.
        for i in range(len(items)):
            a1, b1, _t1 = items[i]
            for j in range(i + 1, len(items)):
                a2, b2, _t2 = items[j]
                if a2 >= b1:
                    break
                return None

        merged_by_cell[cell_id] = items

        # Every current view using this physical cell must request exactly the
        # same writes.  Otherwise that view would observe an unrequested
        # change (or a different replacement).
        using_views = set()
        for view_name, view_cells in views.items():
            if isinstance(view_cells, (list, tuple)) and cell_id in view_cells:
                using_views.add(view_name)
        target_set = set(items)
        for view_name in using_views:
            if view_requests.get((view_name, cell_id), set()) != target_set:
                return None

        # Locate the current protected interval in the raw Markdown snapshot.
        for a, b, text in items:
            try:
                file_a, start_pos = wb.locate(state, cell_id, a)
                file_b, end_pos = wb.locate(state, cell_id, b)
            except Exception:
                return None
            if file_a != file_b:
                return None
            if start_pos[0] != end_pos[0] or start_pos[1] >= end_pos[1]:
                return None
            edits.append(
                {
                    "file": file_a,
                    "start": [int(start_pos[0]), int(start_pos[1])],
                    "end": [int(end_pos[0]), int(end_pos[1])],
                    "text": text,
                }
            )

    # Applying right-to-left is safe for all edits made against one snapshot.
    edits.sort(
        key=lambda edit: (edit["file"], edit["start"][0], edit["start"][1]),
        reverse=True,
    )

    if len(edits) > 500:
        return None
    return edits


def handle(message):
    global _SESSION

    if not isinstance(message, dict):
        return {"kind": "reject", "version": 0}

    kind = message.get("kind")

    if kind == "start":
        try:
            base = copy.deepcopy(message.get("base"))
            events = copy.deepcopy(message.get("events", []))
            fixes = copy.deepcopy(message.get("fixes", []))
        except Exception:
            return {"kind": "reject", "version": 0}
        if not isinstance(base, dict) or not isinstance(events, list):
            return {"kind": "reject", "version": 0}
        if not isinstance(fixes, list):
            return {"kind": "reject", "version": 0}
        version = len(events)
        try:
            edits = _build_edits(base, events, fixes)
        except Exception:
            edits = None
        _SESSION = {
            "base": base,
            "history": list(events),
            "fixes": fixes,
            "version": version,
        }
        if edits is None:
            return {"kind": "reject", "version": version}
        return {"kind": "submit", "version": version, "edits": edits}

    if kind == "stale":
        if _SESSION is None:
            return {"kind": "reject", "version": 0}
        try:
            extra = copy.deepcopy(message.get("events", []))
        except Exception:
            extra = []
        if not isinstance(extra, list):
            extra = []
        _SESSION["history"].extend(extra)
        _SESSION["version"] += len(extra)
        version = _SESSION["version"]
        try:
            edits = _build_edits(
                _SESSION["base"], _SESSION["history"], _SESSION["fixes"]
            )
        except Exception:
            edits = None
        if edits is None:
            return {"kind": "reject", "version": version}
        return {"kind": "submit", "version": version, "edits": edits}

    version = _SESSION["version"] if _SESSION is not None else 0
    return {"kind": "reject", "version": version}
