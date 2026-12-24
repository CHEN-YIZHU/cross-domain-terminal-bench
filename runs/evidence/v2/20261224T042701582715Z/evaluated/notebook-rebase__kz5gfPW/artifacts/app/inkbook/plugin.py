"""Revision-aware, atomic quick-fix adapter for the editor protocol."""
from bisect import bisect_right
from copy import deepcopy

import workbench


_pending = None


class Unsafe(Exception):
    pass


def _integer(value):
    return type(value) is int


class Projection:
    """Resolve lint byte offsets to physical body character offsets."""

    def __init__(self, state):
        self.state = state
        self.views = {}
        self.boundaries = {}

    def span(self, view, span):
        if (not isinstance(span, (list, tuple)) or len(span) != 2
                or not all(_integer(x) for x in span)):
            raise Unsafe
        start, end = span
        if start < 0 or end <= start or view not in self.state['views']:
            raise Unsafe
        if view not in self.views:
            entries = []
            offset = 0
            for key in self.state['views'][view]:
                offset += len(('-- ' + key + '\n').encode('utf-8'))
                size = len(self.state['cells'][key]['body'].encode('utf-8'))
                entries.append((offset, offset + size, key))
                offset += size + 1
            self.views[view] = ([x[0] for x in entries], entries)
        starts, entries = self.views[view]
        index = bisect_right(starts, start) - 1
        if index < 0:
            raise Unsafe
        left, right, key = entries[index]
        if end > right:
            raise Unsafe
        body = self.state['cells'][key]['body']
        if key not in self.boundaries:
            boundaries = {0: 0}
            offset = 0
            for i, char in enumerate(body):
                offset += len(char.encode('utf-8'))
                boundaries[offset] = i + 1
            self.boundaries[key] = boundaries
        boundaries = self.boundaries[key]
        a = boundaries.get(start - left)
        b = boundaries.get(end - left)
        if a is None or b is None or '\n' in body[a:b]:
            raise Unsafe
        return [key, a, b]


def _advance(span, key, start, end, length):
    if span[0] != key or (start == end and length == 0):
        return
    a, b = span[1:]
    if start == end:
        if start <= a:
            span[1] += length
            span[2] += length
        elif start < b:
            raise Unsafe
    elif end <= a:
        delta = length - (end - start)
        span[1] += delta
        span[2] += delta
    elif start < b:
        raise Unsafe


def _proposal(batch):
    events = batch['events']
    state = deepcopy(batch['base'])
    by_revision = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= len(events):
            raise Unsafe
        by_revision.setdefault(revision, []).append(fix)
    active = []
    for revision in range(len(events) + 1):
        projection = Projection(state)
        for fix in by_revision.get(revision, []):
            view = fix['view']
            write = projection.span(view, fix['write'])
            reads = [projection.span(view, span) for span in fix['reads']]
            text = fix['text']
            body = state['cells'][write[0]]['body']
            if (not isinstance(text, str) or not text or '\n' in text
                    or '\r' in text or body[write[1]:write[2]] == text):
                raise Unsafe
            spans = [write] + reads
            active.append((view, write, spans, {s[0] for s in spans}, text))
        if revision == len(events):
            break
        event = events[revision]
        if event['op'] == 'splice':
            key = event['cell']
            body = state['cells'][key]['body']
            start = workbench.offset(body, event['start'])
            end = workbench.offset(body, event['end'])
            for _, _, spans, _, _ in active:
                for span in spans:
                    _advance(span, key, start, end, len(event['text']))
        workbench.apply(state, event)
        for view, _, _, required, _ in active:
            if not required.issubset(state['views'].get(view, [])):
                raise Unsafe

    # Compare current physical spans; original lint offsets need not agree.
    writes = {}
    for view, write, _, _, text in active:
        key, start, end = write
        target = (key, start, end)
        if target in writes:
            prior_text, requesters = writes[target]
            if prior_text != text:
                raise Unsafe
            requesters.add(view)
        else:
            writes[target] = (text, {view})
    users = {}
    for view, keys in state['views'].items():
        for key in keys:
            users.setdefault(key, set()).add(view)
    ordered = sorted(writes)
    previous = None
    for target in ordered:
        key, start, end = target
        if previous is not None and previous[0] == key and start < previous[2]:
            raise Unsafe
        previous = target
        if writes[target][1] != users.get(key, set()):
            raise Unsafe

    edits = []
    for key, start, end in ordered:
        file, raw_start = workbench.locate(state, key, start)
        _, raw_end = workbench.locate(state, key, end)
        edits.append(dict(file=file, start=raw_start, end=raw_end,
                          text=writes[(key, start, end)][0]))
    return dict(kind='submit', version=len(events), edits=edits)


def handle(message):
    """Retain original diagnostics across the host's single stale retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
    else:
        _pending['events'].extend(deepcopy(message['events']))
    try:
        return _proposal(_pending)
    except Unsafe:
        return dict(kind='reject', version=len(_pending['events']))
