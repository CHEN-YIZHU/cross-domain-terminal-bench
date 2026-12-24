"""Translate revision-specific diagnostics into atomic, current editor edits."""
from copy import deepcopy

import workbench


_pending = None


class Unsafe(Exception):
    pass


def _integer(value):
    return type(value) is int


def _span(state, view, span):
    """Resolve byte offsets only in the diagnostic's own projection."""
    if (not isinstance(span, (list, tuple)) or len(span) != 2
            or not all(_integer(x) for x in span)):
        raise Unsafe
    a, b = span
    if a < 0 or b <= a:
        raise Unsafe
    cursor = 0
    for key in state['views'].get(view, []):
        body = state['cells'][key]['body']
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        encoded = body.encode('utf-8')
        if cursor <= a < b <= cursor + len(encoded):
            try:
                left = encoded[:a - cursor].decode('utf-8')
                target = encoded[a - cursor:b - cursor].decode('utf-8')
            except UnicodeDecodeError:
                raise Unsafe
            if '\n' in target:
                raise Unsafe
            return [key, len(left), len(left) + len(target)]
        cursor += len(encoded) + 1
    raise Unsafe


def _diagnostic(state, fix):
    view = fix['view']
    write = _span(state, view, fix['write'])
    reads = [_span(state, view, span) for span in fix['reads']]
    text = fix['text']
    if (not isinstance(text, str) or not text or '\n' in text or '\r' in text
            or text == state['cells'][write[0]]['body'][write[1]:write[2]]):
        raise Unsafe
    return {'view': view, 'write': write, 'spans': [write] + reads,
            'required': {s[0] for s in [write] + reads}, 'text': text}


def _track(diagnostics, state, event):
    """Rebase endpoints, rejecting destruction of any protected character."""
    if event['op'] != 'splice':
        return
    key = event['cell']
    body = state['cells'][key]['body']
    a = workbench.offset(body, event['start'])
    b = workbench.offset(body, event['end'])
    text = event['text']
    if a == b and not text:
        return
    delta = len(text) - (b - a)
    for diagnostic in diagnostics:
        for span in diagnostic['spans']:
            if span[0] != key:
                continue
            start, end = span[1:]
            if (a < end and b > start) or (a == b and start < a < end):
                raise Unsafe
            if b <= start:
                span[1] += delta
                span[2] += delta


def _proposal(batch):
    events = batch['events']
    version = len(events)
    state = deepcopy(batch['base'])
    scheduled = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= batch['initial_version']:
            raise Unsafe
        scheduled.setdefault(revision, []).append(fix)
    diagnostics = []
    for revision in range(version + 1):
        for fix in scheduled.get(revision, []):
            diagnostics.append(_diagnostic(state, fix))
        if revision == version:
            break
        event = events[revision]
        _track(diagnostics, state, event)
        workbench.apply(state, event)
        for diagnostic in diagnostics:
            if not diagnostic['required'].issubset(
                    state['views'].get(diagnostic['view'], [])):
                raise Unsafe

    # Agreement concerns physical spans after rebasing, not projection offsets.
    requests = {}
    for diagnostic in diagnostics:
        key = tuple(diagnostic['write'])
        if key not in requests:
            requests[key] = (diagnostic['text'], set())
        text, views = requests[key]
        if text != diagnostic['text']:
            raise Unsafe
        views.add(diagnostic['view'])

    by_cell = {}
    for (cell, start, end), (text, views) in requests.items():
        current_views = {view for view, cells in state['views'].items() if cell in cells}
        if views != current_views:
            raise Unsafe
        by_cell.setdefault(cell, []).append((start, end, text))

    edits = []
    for cell, writes in by_cell.items():
        previous_end = -1
        for start, end, text in sorted(writes):
            if start < previous_end:
                raise Unsafe
            previous_end = end
            file, first = workbench.locate(state, cell, start)
            _, last = workbench.locate(state, cell, end)
            edits.append({'file': file, 'start': first, 'end': last, 'text': text})
    return {'kind': 'submit', 'version': version, 'edits': edits}


def handle(message):
    """The sole host callback; stale commits replay the original diagnostics."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
        _pending['initial_version'] = len(message['events'])
    else:
        _pending['events'].extend(deepcopy(message['events']))
    try:
        return _proposal(_pending)
    except Unsafe:
        return {'kind': 'reject', 'version': len(_pending['events'])}
