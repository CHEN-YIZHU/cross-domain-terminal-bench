"""Revision-aware, atomic SQL quick fixes for the editor protocol."""
from bisect import bisect_left, bisect_right
from copy import deepcopy

import workbench

_pending = None


class Unsafe(Exception):
    pass


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


class Projection:
    """Resolve byte spans only against the diagnostic's own projection."""

    def __init__(self, state):
        self.state = state
        self.views = {}
        self.boundaries = {}

    def resolve(self, view, span):
        if (not isinstance(span, (list, tuple)) or len(span) != 2
                or not all(integer(x) for x in span)):
            raise Unsafe
        a, b = span
        if a < 0 or a >= b or view not in self.state['views']:
            raise Unsafe
        if view not in self.views:
            starts, segments = [], []
            pos = 0
            for key in self.state['views'][view]:
                pos += len(('-- ' + key + '\n').encode('utf-8'))
                size = len(self.state['cells'][key]['body'].encode('utf-8'))
                starts.append(pos)
                segments.append((key, pos, pos + size))
                pos += size + 1
            self.views[view] = starts, segments
        starts, segments = self.views[view]
        index = bisect_right(starts, a) - 1
        if index < 0:
            raise Unsafe
        key, start, end = segments[index]
        if b > end:
            raise Unsafe
        if key not in self.boundaries:
            offsets = [0]
            total = 0
            for char in self.state['cells'][key]['body']:
                total += len(char.encode('utf-8'))
                offsets.append(total)
            self.boundaries[key] = offsets
        offsets = self.boundaries[key]
        left = bisect_left(offsets, a - start)
        right = bisect_left(offsets, b - start)
        if offsets[left] != a - start or offsets[right] != b - start:
            raise Unsafe
        if '\n' in self.state['cells'][key]['body'][left:right]:
            raise Unsafe
        return [key, left, right]


def rebase(protected, event, state):
    if event['op'] != 'splice':
        return
    key = event['cell']
    body = state['cells'][key]['body']
    left = workbench.offset(body, event['start'])
    right = workbench.offset(body, event['end'])
    delta = len(event['text']) - (right - left)
    for span in protected:
        if span[0] != key:
            continue
        a, b = span[1:]
        if left == right:
            if event['text'] and a < left < b:
                raise Unsafe
        elif left < b and right > a:
            raise Unsafe
        if right <= a:
            span[1] += delta
            span[2] += delta


def propose(batch):
    events, fixes = batch['events'], batch['fixes']
    version = len(events)
    groups = {}
    for fix in fixes:
        revision = fix.get('revision', 0)
        if not integer(revision) or not 0 <= revision <= batch['initial_version']:
            raise Unsafe
        groups.setdefault(revision, []).append(fix)

    state = deepcopy(batch['base'])
    diagnostics = []
    protected = []
    for revision in range(version + 1):
        projection = Projection(state)
        for fix in groups.get(revision, ()):
            view = fix['view']
            write = projection.resolve(view, fix['write'])
            reads = [projection.resolve(view, span) for span in fix['reads']]
            text = fix['text']
            if (not isinstance(text, str) or not text or '\n' in text or '\r' in text
                    or text == state['cells'][write[0]]['body'][write[1]:write[2]]):
                raise Unsafe
            spans = [write] + reads
            diagnostics.append((view, write, text, {span[0] for span in spans}))
            protected.extend(spans)
        if revision == version:
            break
        event = events[revision]
        rebase(protected, event, state)
        workbench.apply(state, event)
        for view, _, _, required in diagnostics:
            if not required.issubset(state['views'].get(view, ())):
                raise Unsafe

    # All diagnoses survived independently. Coalesce only their final writes.
    requests = {}
    for view, (key, a, b), text, _ in diagnostics:
        target = (key, a, b)
        if target in requests:
            old_text, voters = requests[target]
            if old_text != text:
                raise Unsafe
            voters.add(view)
        else:
            requests[target] = (text, {view})

    by_cell = {}
    for (key, a, b), (text, voters) in requests.items():
        users = {view for view, cells in state['views'].items() if key in cells}
        if voters != users:
            raise Unsafe
        by_cell.setdefault(key, []).append((a, b, text))

    edits = []
    for key, writes in by_cell.items():
        writes.sort()
        previous_end = -1
        for a, b, text in writes:
            if a < previous_end:
                raise Unsafe
            previous_end = b
            file, start = workbench.locate(state, key, a)
            _, end = workbench.locate(state, key, b)
            edits.append(dict(file=file, start=start, end=end, text=text))
    edits.sort(key=lambda edit: (edit['file'], edit['start']))
    return dict(kind='submit', version=version, edits=edits)


def handle(message):
    """Retain the original diagnostics across the host's zero-write retry."""
    global _pending
    if message['kind'] == 'start':
        _pending = deepcopy(message)
        _pending['initial_version'] = len(message['events'])
    else:
        _pending['events'].extend(deepcopy(message['events']))
    try:
        return propose(_pending)
    except Unsafe:
        return dict(kind='reject', version=len(_pending['events']))
