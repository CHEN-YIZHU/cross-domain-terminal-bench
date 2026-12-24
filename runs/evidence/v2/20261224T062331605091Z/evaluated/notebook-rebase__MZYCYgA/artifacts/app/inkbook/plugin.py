"""Validate and rebase a complete diagnostic batch before proposing host edits."""
from copy import deepcopy

from workbench import apply, locate, offset


_pending = None


class Unsafe(ValueError):
    pass


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _span(state, view, bounds):
    """Resolve a UTF-8 projection range to a body character interval."""
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or not all(_integer(n) for n in bounds)):
        raise Unsafe()
    left, right = bounds
    if left < 0 or right <= left:
        raise Unsafe()
    cursor = 0
    for key in state['views'][view]:
        body = state['cells'][key]['body']
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        raw = body.encode('utf-8')
        if cursor <= left < right <= cursor + len(raw):
            try:
                prefix = raw[:left - cursor].decode('utf-8')
                target = raw[left - cursor:right - cursor].decode('utf-8')
            except UnicodeDecodeError:
                raise Unsafe() from None
            if '\n' in target:
                raise Unsafe()
            return [key, len(prefix), len(prefix) + len(target)]
        cursor += len(raw) + 1
    raise Unsafe()


def _activate(state, fix):
    view = fix['view']
    if view not in state['views']:
        raise Unsafe()
    write = _span(state, view, fix['write'])
    reads = [_span(state, view, span) for span in fix['reads']]
    text = fix['text']
    if (not isinstance(text, str) or not text or '\n' in text or '\r' in text
            or text == state['cells'][write[0]]['body'][write[1]:write[2]]):
        raise Unsafe()
    return dict(view=view, write=write, spans=[write] + reads, text=text,
                required={span[0] for span in [write] + reads})


def _advance(state, active, event):
    if event['op'] == 'splice':
        key = event['cell']
        body = state['cells'][key]['body']
        left = offset(body, event['start'])
        right = offset(body, event['end'])
        inserted = len(event['text'])
        if left != right or inserted:
            delta = inserted - (right - left)
            for fix in active:
                for span in fix['spans']:
                    if span[0] != key:
                        continue
                    start, end = span[1:]
                    if end <= left:
                        continue
                    if start >= right:
                        span[1] += delta
                        span[2] += delta
                    else:
                        # Overwritten characters or an insertion in the interior.
                        raise Unsafe()
    apply(state, event)
    for fix in active:
        if not fix['required'].issubset(state['views'].get(fix['view'], [])):
            raise Unsafe()


def _proposal(batch):
    events = batch['events']
    state = deepcopy(batch['base'])
    scheduled = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= len(events):
            raise Unsafe()
        scheduled.setdefault(revision, []).append(fix)
    active = []
    for revision in range(len(events) + 1):
        if revision:
            _advance(state, active, events[revision - 1])
        for fix in scheduled.get(revision, []):
            active.append(_activate(state, fix))

    # Compare physical intervals only after every diagnostic has been rebased.
    writes = {}
    for fix in active:
        key, start, end = fix['write']
        identity = (key, start, end, fix['text'])
        writes.setdefault(identity, set()).add(fix['view'])
    by_cell = {}
    for (key, start, end, text), views in writes.items():
        users = {view for view, cells in state['views'].items() if key in cells}
        if views != users:
            raise Unsafe()
        by_cell.setdefault(key, []).append((start, end, text))
    edits = []
    for key, intervals in by_cell.items():
        intervals.sort()
        previous_end = -1
        for start, end, text in intervals:
            if start < previous_end:
                raise Unsafe()
            previous_end = end
            file, raw_start = locate(state, key, start)
            _, raw_end = locate(state, key, end)
            edits.append(dict(file=file, start=raw_start, end=raw_end, text=text))
    edits.sort(key=lambda e: (e['file'], e['start']))
    return dict(kind='submit', version=len(events), edits=edits)


def handle(message):
    """Legacy start/stale callback; the host alone commits returned edits."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
    else:
        _pending['events'].extend(deepcopy(message['events']))
    try:
        return _proposal(_pending)
    except (Unsafe, KeyError, IndexError, TypeError, UnicodeError):
        return dict(kind='reject', version=len(_pending['events']))
