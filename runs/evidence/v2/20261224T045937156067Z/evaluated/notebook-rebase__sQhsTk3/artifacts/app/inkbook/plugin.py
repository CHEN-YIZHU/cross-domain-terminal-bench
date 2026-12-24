"""Revision-aware, atomic SQL quick-fix proposals for the editor host."""
from copy import deepcopy

import workbench


_pending = None


class Unsafe(Exception):
    pass


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _span(state, view, span):
    """Resolve a UTF-8 projection range to a physical code-point range."""
    if (not isinstance(span, (list, tuple)) or len(span) != 2
            or not all(_integer(x) for x in span)):
        raise Unsafe
    start, end = span
    if start < 0 or end <= start:
        raise Unsafe
    cursor = 0
    for key in state['views'].get(view, []):
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        body = state['cells'][key]['body']
        encoded = body.encode('utf-8')
        if cursor <= start < end <= cursor + len(encoded):
            try:
                prefix = encoded[:start - cursor].decode('utf-8')
                target = encoded[start - cursor:end - cursor].decode('utf-8')
            except UnicodeDecodeError:
                raise Unsafe
            if '\n' in target:
                raise Unsafe
            return [key, len(prefix), len(prefix) + len(target)], target
        cursor += len(encoded) + 1
    raise Unsafe


def _activate(state, fix):
    view = fix['view']
    write, old = _span(state, view, fix['write'])
    text = fix['text']
    if not isinstance(text, str) or not text or '\n' in text or '\r' in text or text == old:
        raise Unsafe
    protected = [write]
    for span in fix['reads']:
        read, _ = _span(state, view, span)
        protected.append(read)
    return dict(view=view, text=text, protected=protected,
                required={span[0] for span in protected})


def _advance(state, active, event):
    if event['op'] == 'splice':
        key = event['cell']
        body = state['cells'][key]['body']
        left = workbench.offset(body, event['start'])
        right = workbench.offset(body, event['end'])
        delta = len(event['text']) - (right - left)
        if left != right or event['text']:
            for fix in active:
                for span in fix['protected']:
                    cell, start, end = span
                    if cell != key:
                        continue
                    if left == right:
                        if start < left < end:
                            raise Unsafe
                    elif left < end and right > start:
                        raise Unsafe
                    if right <= start:
                        span[1] += delta
                        span[2] += delta
    workbench.apply(state, event)
    if event['op'] in ('view', 'drop'):
        for fix in active:
            current = state['views'].get(fix['view'], [])
            if not fix['required'].issubset(current):
                raise Unsafe


def _propose(batch):
    events = batch['events']
    version = len(events)
    reject = dict(kind='reject', version=version)
    try:
        state = deepcopy(batch['base'])
        by_revision = {}
        for fix in batch['fixes']:
            revision = fix.get('revision', 0)
            if not _integer(revision) or not 0 <= revision <= batch['initial_count']:
                raise Unsafe
            by_revision.setdefault(revision, []).append(fix)
        active = []
        for revision in range(version + 1):
            for fix in by_revision.get(revision, []):
                active.append(_activate(state, fix))
            if revision < version:
                _advance(state, active, events[revision])

        # Every diagnostic was checked above, even if its write is duplicated.
        writes = {}
        for fix in active:
            cell, start, end = fix['protected'][0]
            source = (cell, start, end)
            if source in writes and writes[source]['text'] != fix['text']:
                raise Unsafe
            entry = writes.setdefault(source, dict(text=fix['text'], views=set()))
            entry['views'].add(fix['view'])

        previous = {}
        for (cell, start, end), entry in sorted(writes.items()):
            if start < previous.get(cell, -1):
                raise Unsafe
            previous[cell] = end
            for view, cells in state['views'].items():
                if cell in cells and view not in entry['views']:
                    raise Unsafe

        edits = []
        for (cell, start, end), entry in writes.items():
            filename, first = workbench.locate(state, cell, start)
            _, last = workbench.locate(state, cell, end)
            edits.append(dict(file=filename, start=first, end=last, text=entry['text']))
        edits.sort(key=lambda edit: (edit['file'], edit['start']))
        return dict(kind='submit', version=version, edits=edits)
    except Unsafe:
        return reject


def handle(message):
    """Preserve the original diagnostics across the host's one stale retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
        _pending['initial_count'] = len(message['events'])
    else:
        _pending['events'].extend(deepcopy(message['events']))
    return _propose(_pending)
