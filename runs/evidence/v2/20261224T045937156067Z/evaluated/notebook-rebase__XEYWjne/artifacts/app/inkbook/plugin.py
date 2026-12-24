"""Revision-aware, atomic quick-fix proposals for the editor host."""

from copy import deepcopy

import workbench


_pending = None


def _span(state, view, span):
    """Resolve a UTF-8 projection span to a physical code point interval."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    left, right = span
    if type(left) is not int or type(right) is not int or not 0 <= left < right:
        return None
    cursor = 0
    for key in state['views'].get(view, []):
        body = state['cells'][key]['body']
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        raw = body.encode('utf-8')
        if cursor <= left < right <= cursor + len(raw):
            try:
                prefix = raw[:left - cursor].decode('utf-8')
                target = raw[left - cursor:right - cursor].decode('utf-8')
            except UnicodeDecodeError:
                return None
            if '\n' in target:
                return None
            return [key, len(prefix), len(prefix) + len(target)]
        cursor += len(raw) + 1
    return None


def _activate(state, fix):
    view = fix['view']
    if view not in state['views']:
        return None
    write = _span(state, view, fix['write'])
    if write is None:
        return None
    protected = [write]
    for read in fix['reads']:
        resolved = _span(state, view, read)
        if resolved is None:
            return None
        protected.append(resolved)
    text = fix['text']
    key, left, right = write
    if (not isinstance(text, str) or not text or '\r' in text or '\n' in text
            or text == state['cells'][key]['body'][left:right]):
        return None
    return dict(view=view, text=text, protected=protected,
                required={span[0] for span in protected})


def _rebase(active, state, event):
    """Keep original characters, including their continuous adjacency."""
    if event['op'] != 'splice':
        return True
    key = event['cell']
    body = state['cells'][key]['body']
    left = workbench.offset(body, event['start'])
    right = workbench.offset(body, event['end'])
    inserted = len(event['text'])
    if left == right and inserted == 0:
        return True
    shift = inserted - (right - left)
    for fix in active:
        for span in fix['protected']:
            cell, start, end = span
            if cell != key:
                continue
            if left == right:
                if start < left < end:
                    return False
            elif left < end and right > start:
                return False
            # Insertions at the left edge belong before the protected text;
            # insertions at the right edge belong after it.
            if right <= start:
                span[1] += shift
                span[2] += shift
    return True


def _proposal(batch):
    events = batch['events']
    version = len(events)
    reject = dict(kind='reject', version=version)
    state = deepcopy(batch['base'])
    by_revision = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if type(revision) is not int or not 0 <= revision <= version:
            return reject
        by_revision.setdefault(revision, []).append(fix)
    active = []
    for revision in range(version + 1):
        if revision:
            event = events[revision - 1]
            if not _rebase(active, state, event):
                return reject
            workbench.apply(state, event)
            for fix in active:
                if not fix['required'].issubset(state['views'].get(fix['view'], [])):
                    return reject
        for fix in by_revision.get(revision, []):
            tracked = _activate(state, fix)
            if tracked is None:
                return reject
            active.append(tracked)

    # An exact physical write may have many diagnostics. Every diagnostic has
    # already passed its own lifetime/read checks; coalesce only for output.
    writes = {}
    for fix in active:
        key, left, right = fix['protected'][0]
        identity = (key, left, right)
        if identity in writes:
            text, views = writes[identity]
            if text != fix['text']:
                return reject
            views.add(fix['view'])
        else:
            writes[identity] = (fix['text'], {fix['view']})

    users = {}
    for view, keys in state['views'].items():
        for key in keys:
            users.setdefault(key, set()).add(view)
    previous = {}
    edits = []
    for (key, left, right), (text, views) in sorted(writes.items()):
        if views != users.get(key, set()):
            return reject
        if left < previous.get(key, -1):
            return reject
        previous[key] = right
        filename, start = workbench.locate(state, key, left)
        _, end = workbench.locate(state, key, right)
        edits.append(dict(file=filename, start=start, end=end, text=text))
    if not edits:
        return reject
    return dict(kind='submit', version=version, edits=edits)


def handle(message):
    """Keep the original diagnostics across the host's zero-write stale retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
    else:
        _pending['events'].extend(deepcopy(message['events']))
    return _proposal(_pending)
