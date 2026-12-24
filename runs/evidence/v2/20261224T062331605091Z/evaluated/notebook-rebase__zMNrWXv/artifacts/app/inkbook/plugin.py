"""Transactional quick fixes for projected Markdown SQL cells."""
from bisect import bisect_right
from copy import deepcopy

import workbench


_pending = None


def _integer(value):
    return type(value) is int


def _layout(state, view):
    """Index body regions in the UTF-8 projection, excluding wrappers."""
    starts, regions = [], []
    offset = 0
    for key in state['views'][view]:
        body = state['cells'][key]['body'].encode('utf-8')
        offset += len(('-- ' + key + '\n').encode('utf-8'))
        starts.append(offset)
        regions.append((key, offset, body))
        offset += len(body) + 1
    return starts, regions


def _span(layout, span):
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    a, b = span
    if not _integer(a) or not _integer(b) or a < 0 or b <= a:
        return None
    starts, regions = layout
    i = bisect_right(starts, a) - 1
    if i < 0:
        return None
    key, origin, body = regions[i]
    a, b = a - origin, b - origin
    if b > len(body):
        return None
    try:
        prefix = body[:a].decode('utf-8')
        selected = body[a:b].decode('utf-8')
    except UnicodeDecodeError:
        return None
    if '\n' in selected:
        return None
    return [key, len(prefix), len(prefix) + len(selected)]


def _activate(state, fixes, active):
    layouts = {}
    for fix in fixes:
        view = fix['view']
        if view not in state['views']:
            return False
        if view not in layouts:
            layouts[view] = _layout(state, view)
        layout = layouts[view]
        write = _span(layout, fix['write'])
        reads = [_span(layout, span) for span in fix['reads']]
        if write is None or any(span is None for span in reads):
            return False
        text = fix['text']
        key, a, b = write
        if (not isinstance(text, str) or not text or '\n' in text or '\r' in text
                or text == state['cells'][key]['body'][a:b]):
            return False
        protected = [write] + reads
        active.append(dict(view=view, write=write, protected=protected,
                           required={span[0] for span in protected}, text=text))
    return True


def _advance(state, event, active):
    if event['op'] == 'splice':
        key = event['cell']
        body = state['cells'][key]['body']
        start = workbench.offset(body, event['start'])
        end = workbench.offset(body, event['end'])
        delta = len(event['text']) - (end - start)
        for fix in active:
            for span in fix['protected']:
                cell, a, b = span
                if cell != key:
                    continue
                if start == end:
                    if a < start < b:
                        return False
                elif start < b and end > a:
                    return False
                if end <= a:
                    span[1] += delta
                    span[2] += delta
    workbench.apply(state, event)
    for fix in active:
        members = state['views'].get(fix['view'], [])
        if not fix['required'].issubset(members):
            return False
    return True


def _propose(batch):
    events = batch['events']
    version = len(events)
    rejection = dict(kind='reject', version=version)
    by_revision = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= version:
            return rejection
        by_revision.setdefault(revision, []).append(fix)
    state = deepcopy(batch['base'])
    active = []
    for revision in range(version + 1):
        if not _activate(state, by_revision.get(revision, []), active):
            return rejection
        if revision < version and not _advance(state, events[revision], active):
            return rejection

    # Every diagnostic was checked independently; only now coalesce writes.
    writes = {}
    for fix in active:
        key, a, b = fix['write']
        identity = (key, a, b)
        if identity in writes:
            text, views = writes[identity]
            if text != fix['text']:
                return rejection
            views.add(fix['view'])
        else:
            writes[identity] = (fix['text'], {fix['view']})
    users = {}
    for view, cells in state['views'].items():
        for key in cells:
            users.setdefault(key, set()).add(view)
    previous = {}
    edits = []
    for (key, a, b), (text, views) in sorted(writes.items()):
        if views != users.get(key, set()) or a < previous.get(key, -1):
            return rejection
        previous[key] = b
        name, start = workbench.locate(state, key, a)
        _, end = workbench.locate(state, key, b)
        edits.append(dict(file=name, start=start, end=end, text=text))
    return dict(kind='submit', version=version, edits=edits)


def handle(message):
    """Propose an atomic batch, replaying original diagnostics on retries."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
    else:
        _pending['events'].extend(deepcopy(message['events']))
    return _propose(_pending)
