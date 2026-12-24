"""Revision-aware, atomic quick-fix proposals for the Inkbook host."""
from copy import deepcopy
import workbench


_pending = None


def _integer(value):
    return type(value) is int


def _resolve(state, view, span):
    """Translate a lint UTF-8 span to a cell and code-point interval."""
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise ValueError('span')
    a, b = span
    if not _integer(a) or not _integer(b) or not 0 <= a < b:
        raise ValueError('span')
    cursor = 0
    for key in state['views'][view]:
        body = state['cells'][key]['body']
        raw = body.encode('utf-8')
        start = cursor + len(('-- ' + key + '\n').encode('utf-8'))
        end = start + len(raw)
        if start <= a < b <= end:
            # Both decodes must succeed: byte offsets may not split a scalar.
            prefix = raw[:a - start].decode('utf-8')
            target = raw[a - start:b - start].decode('utf-8')
            if '\n' in target:
                raise ValueError('multiline span')
            return [key, len(prefix), len(prefix) + len(target)]
        cursor = end + 1
    raise ValueError('span outside a body line')


def _activate(state, fix):
    view = fix['view']
    if view not in state['views']:
        raise ValueError('missing diagnostic view')
    write = _resolve(state, view, fix['write'])
    reads = [_resolve(state, view, span) for span in fix['reads']]
    text = fix['text']
    key, a, b = write
    if (not isinstance(text, str) or not text or '\n' in text or '\r' in text
            or text == state['cells'][key]['body'][a:b]):
        raise ValueError('replacement')
    return dict(view=view, write=write, spans=[write] + reads,
                required={s[0] for s in [write] + reads}, text=text)


def _advance(state, event, active):
    """Keep interval identity, rejecting any interruption of its characters."""
    if event['op'] == 'splice':
        key = event['cell']
        body = state['cells'][key]['body']
        left = workbench.offset(body, event['start'])
        right = workbench.offset(body, event['end'])
        delta = len(event['text']) - (right - left)
        for diagnostic in active:
            for span in diagnostic['spans']:
                if span[0] != key or (left == right and not event['text']):
                    continue
                a, b = span[1:]
                if right <= a:
                    span[1] += delta
                    span[2] += delta
                elif left >= b:
                    pass
                else:
                    # This includes insertion strictly inside the interval,
                    # and any replacement/deletion touching its characters.
                    raise ValueError('protected text changed')
    workbench.apply(state, event)
    for diagnostic in active:
        members = state['views'].get(diagnostic['view'], ())
        if not diagnostic['required'].issubset(members):
            raise ValueError('required cell unlinked')


def _proposal(batch):
    events = batch['events']
    version = len(events)
    reject = dict(kind='reject', version=version)
    state = deepcopy(batch['base'])
    waiting = {}
    for fix in batch['fixes']:
        revision = fix.get('revision', 0)
        if not _integer(revision) or not 0 <= revision <= batch['initial_count']:
            return reject
        waiting.setdefault(revision, []).append(fix)
    active = []
    try:
        for revision in range(version + 1):
            for fix in waiting.get(revision, ()):
                active.append(_activate(state, fix))
            if revision < version:
                _advance(state, events[revision], active)

        # Agreement is on the physical interval after replay, not lint offsets.
        writes = {}
        for diagnostic in active:
            span = tuple(diagnostic['write'])
            text = diagnostic['text']
            if span in writes:
                old_text, requesters = writes[span]
                if old_text != text:
                    return reject
                requesters.add(diagnostic['view'])
            else:
                writes[span] = (text, {diagnostic['view']})

        owners = {}
        for view, cells in state['views'].items():
            for key in cells:
                owners.setdefault(key, set()).add(view)
        by_cell = {}
        for (key, a, b), (text, requesters) in writes.items():
            if requesters != owners.get(key, set()):
                return reject
            by_cell.setdefault(key, []).append((a, b, text))

        edits = []
        for key, spans in by_cell.items():
            previous_end = -1
            for a, b, text in sorted(spans):
                if a < previous_end:
                    return reject
                previous_end = b
                file, start = workbench.locate(state, key, a)
                _, end = workbench.locate(state, key, b)
                edits.append(dict(file=file, start=start, end=end, text=text))
        edits.sort(key=lambda edit: (edit['file'], edit['start']), reverse=True)
        return dict(kind='submit', version=version, edits=edits)
    except (ValueError, KeyError, IndexError, TypeError, UnicodeError):
        return reject


def handle(message):
    """Retain the original diagnostics across the host's zero-write retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
        _pending['initial_count'] = len(_pending['events'])
    elif message['kind'] == 'stale':
        _pending['events'].extend(deepcopy(message['events']))
    return _proposal(_pending)
