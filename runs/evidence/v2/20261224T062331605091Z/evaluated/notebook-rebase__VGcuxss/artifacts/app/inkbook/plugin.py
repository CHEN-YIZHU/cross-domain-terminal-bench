"""Revision-aware quick fixes for projected Markdown SQL.

Only the host commits edits.  Each proposal is rebuilt from the original
history, including when a host reports that its snapshot has gone stale.
"""
from copy import deepcopy

import workbench


_pending = None


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _span(state, view, span):
    """Resolve UTF-8 projection offsets to a physical body character range."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    start, end = span
    if not _integer(start) or not _integer(end) or not 0 <= start < end:
        return None
    cursor = 0
    for key in state['views'][view]:
        body = state['cells'][key]['body']
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        encoded = body.encode('utf-8')
        limit = cursor + len(encoded)
        if cursor <= start < end <= limit:
            try:
                prefix = encoded[:start - cursor].decode('utf-8')
                target = encoded[start - cursor:end - cursor].decode('utf-8')
            except UnicodeDecodeError:
                return None
            if '\n' in target:
                return None
            return [key, len(prefix), len(prefix) + len(target)]
        cursor = limit + 1
    return None


def _diagnostic(state, fix):
    view = fix['view']
    if view not in state['views']:
        return None
    text = fix['text']
    if not isinstance(text, str) or not text or '\n' in text or '\r' in text:
        return None
    spans = []
    for raw in [fix['write']] + fix['reads']:
        resolved = _span(state, view, raw)
        if resolved is None:
            return None
        spans.append(resolved)
    key, start, end = spans[0]
    if state['cells'][key]['body'][start:end] == text:
        return None
    return {'view': view, 'text': text, 'spans': spans,
            'required': {span[0] for span in spans}}


def _advance(diagnostics, state, event):
    """Preserve character identity, with insertions at either edge outside."""
    if event['op'] == 'splice':
        key = event['cell']
        body = state['cells'][key]['body']
        start = workbench.offset(body, event['start'])
        end = workbench.offset(body, event['end'])
        delta = len(event['text']) - (end - start)
        for diagnostic in diagnostics:
            for span in diagnostic['spans']:
                cell, left, right = span
                if cell != key:
                    continue
                if start == end:
                    if event['text'] and left < start < right:
                        return False
                elif start < right and end > left:
                    return False
                if end <= left:
                    span[1] += delta
                    span[2] += delta
    workbench.apply(state, event)
    # Check after every event: removal and later restoration cannot revive a fix.
    for diagnostic in diagnostics:
        linked = state['views'].get(diagnostic['view'], [])
        if not diagnostic['required'].issubset(linked):
            return False
    return True


def _proposal(batch):
    events = batch['events']
    version = len(events)
    reject = {'kind': 'reject', 'version': version}
    by_revision = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= version:
            return reject
        by_revision.setdefault(revision, []).append(fix)
    state = deepcopy(batch['base'])
    diagnostics = []
    for revision in range(version + 1):
        for fix in by_revision.get(revision, []):
            diagnostic = _diagnostic(state, fix)
            if diagnostic is None:
                return reject
            diagnostics.append(diagnostic)
        if revision < version and not _advance(diagnostics, state, events[revision]):
            return reject

    # Deduplicate only after every diagnostic (including its reads) has survived.
    writes = {}
    for diagnostic in diagnostics:
        cell, start, end = diagnostic['spans'][0]
        key = (cell, start, end, diagnostic['text'])
        writes.setdefault(key, set()).add(diagnostic['view'])
    ordered = sorted(writes)
    previous = None
    for key in ordered:
        cell, start, end, text = key
        if previous is not None and previous[0] == cell and start < previous[2]:
            return reject
        previous = key
        viewers = {view for view, cells in state['views'].items() if cell in cells}
        if writes[key] != viewers:
            return reject

    edits = []
    for cell, start, end, text in ordered:
        filename, first = workbench.locate(state, cell, start)
        _, last = workbench.locate(state, cell, end)
        edits.append({'file': filename, 'start': first, 'end': last, 'text': text})
    return {'kind': 'submit', 'version': version, 'edits': edits}


def handle(message):
    """Handle the legacy start callback and its optional stale retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
    else:
        _pending['events'].extend(deepcopy(message['events']))
    return _proposal(_pending)
