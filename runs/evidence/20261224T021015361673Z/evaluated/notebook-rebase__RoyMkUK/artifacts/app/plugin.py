"""Rebase lint spans by identity, then propose one atomic editor transaction."""

from bisect import bisect_left, bisect_right
from copy import deepcopy

import workbench as wb


class _Batch:
    def __init__(self, message):
        self.state = deepcopy(message['base'])
        self.version = 0
        self.safe = True
        self.spans = {}
        self.fixes = []
        self.required = {}

        # Byte coordinates belong to the original virtual documents only.
        # Each entry below describes a body, excluding its virtual wrapper.
        layouts = {}
        boundaries = {}
        for view, ids in self.state['views'].items():
            entries = []
            cursor = 0
            for key in ids:
                body = self.state['cells'][key]['body']
                cursor += len(('-- ' + key + '\n').encode('utf-8'))
                end = cursor + len(body.encode('utf-8'))
                entries.append((cursor, end, key))
                cursor = end + 1
            layouts[view] = (entries, [entry[0] for entry in entries])

        def resolve(view, span):
            if (not isinstance(span, (list, tuple)) or len(span) != 2
                    or any(type(x) is not int for x in span)):
                raise ValueError('invalid byte span')
            a, b = span
            if a < 0 or b <= a or view not in layouts:
                raise ValueError('empty or unknown span')
            entries, starts = layouts[view]
            i = bisect_right(starts, a) - 1
            if i < 0:
                raise ValueError('wrapper span')
            start, end, key = entries[i]
            if b > end:
                raise ValueError('span outside body')
            body = self.state['cells'][key]['body']
            if key not in boundaries:
                offsets = [0]
                total = 0
                for char in body:
                    total += len(char.encode('utf-8'))
                    offsets.append(total)
                boundaries[key] = offsets
            offsets = boundaries[key]
            a, b = a - start, b - start
            left, right = bisect_left(offsets, a), bisect_left(offsets, b)
            if offsets[left] != a or offsets[right] != b:
                raise ValueError('split Unicode character')
            if '\n' in body[left:right]:
                raise ValueError('span crosses a line')
            identity = (key, left, right)
            if identity not in self.spans:
                self.spans[identity] = [key, left, right]
            return self.spans[identity]

        try:
            for fix in message['fixes']:
                view = fix['view']
                write = resolve(view, fix['write'])
                protected = [write]
                protected.extend(resolve(view, read) for read in fix['reads'])
                self.required.setdefault(view, set()).update(s[0] for s in protected)
                self.fixes.append((view, write, fix['text']))
        except (ValueError, KeyError, IndexError, TypeError):
            self.safe = False

    def replay(self, events):
        for event in events:
            if self.safe and event['op'] == 'splice':
                key = event['cell']
                body = self.state['cells'][key]['body']
                a = wb.offset(body, event['start'])
                b = wb.offset(body, event['end'])
                size = len(event['text'])
                if a != b or size:
                    for span in self.spans.values():
                        if span[0] != key:
                            continue
                        left, right = span[1:]
                        if a < right and b > left:
                            self.safe = False
                            break
                        if a == b and left < a < right:
                            self.safe = False
                            break
                        # A left-edge insertion precedes the original text;
                        # a right-edge insertion follows it.
                        if b <= left:
                            delta = size - (b - a)
                            span[1] += delta
                            span[2] += delta
            wb.apply(self.state, event)
            self.version += 1
            if self.safe and event['op'] in ('view', 'drop'):
                for view, required in self.required.items():
                    if not required.issubset(self.state['views'].get(view, [])):
                        self.safe = False
                        break

    def proposal(self):
        reject = {'kind': 'reject', 'version': self.version}
        if not self.safe:
            return reject

        # Merge exact requests, retaining the views which authorized each one.
        requests = {}
        for view, (key, a, b), text in self.fixes:
            requests.setdefault((key, a, b, text), set()).add(view)
        users = {}
        for view, ids in self.state['views'].items():
            for key in ids:
                users.setdefault(key, set()).add(view)
        by_cell = {}
        for (key, a, b, text), views in requests.items():
            if users.get(key, set()) != views:
                return reject
            by_cell.setdefault(key, []).append((a, b, text))

        edits = []
        for key, writes in by_cell.items():
            writes.sort()
            previous_end = -1
            for a, b, text in writes:
                if a < previous_end:
                    return reject
                previous_end = b
                file, start = wb.locate(self.state, key, a)
                _, end = wb.locate(self.state, key, b)
                edits.append({'file': file, 'start': start, 'end': end, 'text': text})
        # Coordinates all refer to this snapshot. Descending order also makes
        # the returned edits directly applicable without shifting later ones.
        edits.sort(key=lambda edit: (edit['file'], edit['start']), reverse=True)
        return {'kind': 'submit', 'version': self.version, 'edits': edits}


_batch = None


def handle(message):
    global _batch
    if message['kind'] == 'start':
        _batch = _Batch(message)
    elif message['kind'] != 'stale' or _batch is None:
        return {'kind': 'reject', 'version': 0}
    _batch.replay(message['events'])
    return _batch.proposal()
