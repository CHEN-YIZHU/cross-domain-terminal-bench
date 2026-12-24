"""Revision-aware, atomic SQL quick-fix adapter for the editor protocol."""
from bisect import bisect_right
from copy import deepcopy

import workbench


_pending = None


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _projection(state, view):
    """Describe body byte ranges, leaving wrapper bytes outside every range."""
    segments = []
    cursor = 0
    for key in state['views'][view]:
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        body = state['cells'][key]['body'].encode('utf-8')
        segments.append((cursor, cursor + len(body), key, body))
        cursor += len(body) + 1
    return segments, [part[0] for part in segments]


def _span(projection, span):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise ValueError('span')
    a, b = span
    if not _integer(a) or not _integer(b) or a < 0 or b <= a:
        raise ValueError('span')
    segments, starts = projection
    i = bisect_right(starts, a) - 1
    if i < 0:
        raise ValueError('wrapper')
    left, right, key, body = segments[i]
    if b > right:
        raise ValueError('body boundary')
    # Decoding both pieces validates UTF-8 boundaries, without normalizing text.
    prefix = body[:a - left].decode('utf-8')
    selected = body[a - left:b - left].decode('utf-8')
    if '\n' in selected:
        raise ValueError('line boundary')
    return [key, len(prefix), len(prefix) + len(selected)]


def _evaluate(batch):
    events = batch['events']
    version = len(events)
    rejected = dict(kind='reject', version=version)
    state = deepcopy(batch['base'])
    at_revision = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= version:
            return rejected
        at_revision.setdefault(revision, []).append(fix)

    active = []
    for revision in range(version + 1):
        projections = {}
        for fix in at_revision.get(revision, []):
            view = fix['view']
            if view not in state['views']:
                return rejected
            if view not in projections:
                projections[view] = _projection(state, view)
            projection = projections[view]
            try:
                write = _span(projection, fix['write'])
                reads = [_span(projection, read) for read in fix['reads']]
            except (ValueError, UnicodeError, TypeError):
                return rejected
            key, start, end = write
            text = fix['text']
            if not text or '\n' in text or '\r' in text:
                return rejected
            if state['cells'][key]['body'][start:end] == text:
                return rejected
            spans = [write] + reads
            active.append(dict(view=view, write=write, spans=spans,
                               required={span[0] for span in spans}, text=text))

        if revision == version:
            break
        event = events[revision]
        if event['op'] == 'splice':
            key = event['cell']
            body = state['cells'][key]['body']
            a = workbench.offset(body, event['start'])
            b = workbench.offset(body, event['end'])
            delta = len(event['text']) - (b - a)
            for diagnostic in active:
                for span in diagnostic['spans']:
                    if span[0] != key:
                        continue
                    start, end = span[1:]
                    if a == b:
                        if start < a < end and event['text']:
                            return rejected
                        if a <= start:
                            span[1] += delta
                            span[2] += delta
                    else:
                        if a < end and b > start:
                            return rejected
                        if b <= start:
                            span[1] += delta
                            span[2] += delta
        workbench.apply(state, event)
        for diagnostic in active:
            current = state['views'].get(diagnostic['view'], [])
            if not diagnostic['required'].issubset(current):
                return rejected

    # All diagnostics, including duplicates, have now survived independently.
    writes = {}
    for diagnostic in active:
        source = tuple(diagnostic['write'])
        text = diagnostic['text']
        if source in writes:
            old_text, requesting = writes[source]
            if old_text != text:
                return rejected
            requesting.add(diagnostic['view'])
        else:
            writes[source] = (text, {diagnostic['view']})

    by_cell = {}
    for (key, start, end), (text, requesting) in writes.items():
        observers = {view for view, cells in state['views'].items() if key in cells}
        if observers != requesting:
            return rejected
        by_cell.setdefault(key, []).append((start, end, text))

    edits = []
    for key, targets in by_cell.items():
        targets.sort()
        previous_end = -1
        for start, end, text in targets:
            if start < previous_end:
                return rejected
            previous_end = end
            file, raw_start = workbench.locate(state, key, start)
            _, raw_end = workbench.locate(state, key, end)
            edits.append(dict(file=file, start=raw_start, end=raw_end, text=text))
    edits.sort(key=lambda edit: (edit['file'], edit['start']), reverse=True)
    return dict(kind='submit', version=version, edits=edits)


def handle(message):
    """Handle a fresh batch or recheck its original fixes after a stale commit."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
    else:
        _pending['events'].extend(deepcopy(message['events']))
    return _evaluate(_pending)
