"""Atomic editor proposals, rebased by character identity through user history."""
from copy import deepcopy

import workbench


_pending = None


def _integer(value):
    return type(value) is int


def _span(state, view, source):
    """Resolve UTF-8 projection offsets once, in the diagnostic's snapshot."""
    if not isinstance(source, (list, tuple)) or len(source) != 2:
        raise ValueError("span")
    a, b = source
    if not _integer(a) or not _integer(b) or not 0 <= a < b:
        raise ValueError("span")
    cursor = 0
    for key in state["views"][view]:
        cursor += len(("-- " + key + "\n").encode("utf-8"))
        raw = state["cells"][key]["body"].encode("utf-8")
        if cursor <= a < b <= cursor + len(raw):
            left, right = a - cursor, b - cursor
            try:
                prefix = raw[:left].decode("utf-8")
                target = raw[left:right].decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError("character boundary") from None
            if "\n" in target:
                raise ValueError("line crossing")
            return [key, len(prefix), len(prefix) + len(target)]
        cursor += len(raw) + 1
    raise ValueError("outside body")


def _activate(state, fix):
    view = fix["view"]
    if view not in state["views"]:
        raise ValueError("missing view")
    write = _span(state, view, fix["write"])
    reads = [_span(state, view, span) for span in fix["reads"]]
    text = fix["text"]
    key, a, b = write
    if (not isinstance(text, str) or not text or "\n" in text or "\r" in text
            or text == state["cells"][key]["body"][a:b]):
        raise ValueError("replacement")
    return dict(view=view, text=text, spans=[write] + reads,
                required={span[0] for span in [write] + reads})


def _advance(state, active, event):
    """Keep only the original characters, never re-find matching text."""
    if event["op"] == "splice":
        key = event["cell"]
        body = state["cells"][key]["body"]
        a = workbench.offset(body, event["start"])
        b = workbench.offset(body, event["end"])
        delta = len(event["text"]) - (b - a)
        for fix in active:
            for span in fix["spans"]:
                cell, left, right = span
                if cell != key:
                    continue
                if b <= left:
                    span[1] += delta
                    span[2] += delta
                elif a >= right:
                    continue
                else:
                    # This includes insertions strictly inside the span, and
                    # replacements of any original character (even identical).
                    raise ValueError("protected characters changed")
    workbench.apply(state, event)
    for fix in active:
        if not fix["required"].issubset(state["views"].get(fix["view"], [])):
            raise ValueError("required cell lost")


def _propose(batch):
    events = batch["events"]
    version = len(events)
    reject = dict(kind="reject", version=version)
    try:
        by_revision = {}
        for fix in batch["fixes"]:
            revision = fix.get("revision", 0)
            if not _integer(revision) or not 0 <= revision <= batch["initial_version"]:
                return reject
            by_revision.setdefault(revision, []).append(fix)
        state = deepcopy(batch["base"])
        active = []
        for revision in range(version + 1):
            if revision:
                _advance(state, active, events[revision - 1])
            for fix in by_revision.get(revision, []):
                active.append(_activate(state, fix))

        # Deduplicate only after validating each diagnostic's reads and history.
        writes = {}
        for fix in active:
            key, a, b = fix["spans"][0]
            identity = (key, a, b)
            if identity in writes:
                text, views = writes[identity]
                if text != fix["text"]:
                    return reject
                views.add(fix["view"])
            else:
                writes[identity] = (fix["text"], {fix["view"]})

        owners = {}
        for view, cells in state["views"].items():
            for key in cells:
                owners.setdefault(key, set()).add(view)
        previous = {}
        edits = []
        for (key, a, b), (text, views) in sorted(writes.items()):
            if a < previous.get(key, -1) or views != owners.get(key, set()):
                return reject
            previous[key] = b
            file, start = workbench.locate(state, key, a)
            _, end = workbench.locate(state, key, b)
            edits.append(dict(file=file, start=start, end=end, text=text))
        return dict(kind="submit", version=version, edits=edits)
    except (ValueError, KeyError, TypeError, IndexError):
        return reject


def handle(message):
    """Retain original diagnostics across the host's zero-write stale retry."""
    global _pending
    if message["kind"] == "start":
        _pending = deepcopy(message)
        _pending["initial_version"] = len(_pending["events"])
    elif message["kind"] == "stale":
        _pending["events"].extend(deepcopy(message["events"]))
    return _propose(_pending)
