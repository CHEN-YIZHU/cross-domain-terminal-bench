"""Revision-aware, atomic adapter for the editor's batch protocol."""
from copy import deepcopy
import workbench


_pending = None


def _integer(value):
    return type(value) is int


def _resolve(state, view, span):
    """Translate a projection byte span into a physical body character span."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise ValueError('span')
    start, end = span
    if not _integer(start) or not _integer(end) or not 0 <= start < end:
        raise ValueError('span')
    cursor = 0
    for key in state['views'][view]:
        cursor += len(('-- ' + key + '\n').encode('utf-8'))
        body = state['cells'][key]['body']
        encoded = body.encode('utf-8')
        if cursor <= start < end <= cursor + len(encoded):
            left = start - cursor
            right = end - cursor
            prefix = encoded[:left].decode('utf-8')
            target = encoded[left:right].decode('utf-8')
            if '\n' in target:
                raise ValueError('multiline span')
            return [key, len(prefix), len(prefix) + len(target)]
        cursor += len(encoded) + 1
    raise ValueError('span outside body')


def _diagnostic(state, fix):
    view = fix['view']
    write = _resolve(state, view, fix['write'])
    reads = [_resolve(state, view, span) for span in fix['reads']]
    text = fix['text']
    if not isinstance(text, str) or not text or '\r' in text or '\n' in text:
        raise ValueError('replacement')
    key, start, end = write
    if text == state['cells'][key]['body'][start:end]:
        raise ValueError('unchanged replacement')
    return dict(view=view, write=write, spans=[write] + reads, text=text,
                required={span[0] for span in [write] + reads})


def _advance(state, event, active):
    if event['op'] == 'splice':
        key = event['cell']
        body = state['cells'][key]['body']
        left = workbench.offset(body, event['start'])
        right = workbench.offset(body, event['end'])
        inserted = len(event['text'])
        delta = inserted - (right - left)
        for diagnostic in active:
            for span in diagnostic['spans']:
                if span[0] != key:
                    continue
                start, end = span[1:]
                if left < right and left < end and right > start:
                    raise ValueError('protected characters removed')
                if inserted and start < left < end:
                    raise ValueError('protected adjacency broken')
                if right <= start:
                    span[1] += delta
                    span[2] += delta
    workbench.apply(state, event)
    for diagnostic in active:
        members = state['views'].get(diagnostic['view'], [])
        if not diagnostic['required'].issubset(members):
            raise ValueError('required cell lost')


def _proposal(batch):
    events = batch['events']
    version = len(events)
    reject = dict(kind='reject', version=version)
    state = deepcopy(batch['base'])
    by_revision = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        # A retry cannot make an originally invalid revision valid.
        if not _integer(revision) or not 0 <= revision <= batch['initial_version']:
            return reject
        by_revision.setdefault(revision, []).append(fix)
    active = []
    try:
        for revision in range(version + 1):
            if revision:
                _advance(state, events[revision - 1], active)
            for fix in by_revision.get(revision, []):
                active.append(_diagnostic(state, fix))

        # Every diagnostic has survived independently before duplicate writes merge.
        writes = {}
        for diagnostic in active:
            key, start, end = diagnostic['write']
            target = (key, start, end)
            if target not in writes:
                writes[target] = (diagnostic['text'], set())
            text, views = writes[target]
            if text != diagnostic['text']:
                return reject
            views.add(diagnostic['view'])

        users = {key: set() for key in state['cells']}
        for view, cells in state['views'].items():
            for key in cells:
                users[key].add(view)
        previous = {}
        edits = []
        for (key, start, end), (text, views) in sorted(writes.items()):
            if views != users[key] or start < previous.get(key, -1):
                return reject
            previous[key] = end
            filename, raw_start = workbench.locate(state, key, start)
            _, raw_end = workbench.locate(state, key, end)
            edits.append(dict(file=filename, start=raw_start, end=raw_end, text=text))
        return dict(kind='submit', version=version, edits=edits)
    except (ValueError, KeyError, UnicodeError, IndexError, TypeError):
        return reject


def handle(message):
    """Propose one atomic batch, replaying the original diagnostics on retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
        _pending['initial_version'] = len(_pending['events'])
    else:
        _pending['events'].extend(deepcopy(message['events']))
    return _proposal(_pending)
