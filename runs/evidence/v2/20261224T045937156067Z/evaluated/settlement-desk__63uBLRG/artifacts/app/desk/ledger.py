"""Reconstruct the contractual ledger from overlapping as-of exports."""
import csv
from datetime import date, timedelta
from io import StringIO


def read(files, name):
    return csv.DictReader(StringIO(files[name + '.csv']))


def reconstruct(files):
    cutoff = date.fromisoformat(next(read(files, 'close'))['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in read(files, 'holidays')}
    closing = {r['merchant']: int(r['opening']) for r in read(files, 'merchants')}
    batches = {}
    for r in read(files, 'batches'):
        day = date.fromisoformat(r['date'])
        if day <= cutoff:
            end = day
            count = 0
            while count < 2:
                end += timedelta(days=1)
                if end.weekday() < 5 and end not in holidays:
                    count += 1
            batches[r['id']] = (r['pool'], r['merchant'], day, end)
    net = dict.fromkeys(batches, 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for r in read(files, name):
            if date.fromisoformat(r['received']) > cutoff:
                continue
            revision = int(r['revision'])
            old = latest.get(r['id'])
            if old is None or revision > old[0]:
                latest[r['id']] = (revision, r)
    signs = {'sale': 1, 'refund': -1, 'fee': -1, 'hold': -1, 'release': 1}
    for _, r in latest.values():
        bid = r['batch']
        if (r['status'] != 'posted' or bid not in batches
                or date.fromisoformat(r['date']) > cutoff):
            continue
        amount = int(r['cents'])
        kind = r['kind']
        net[bid] += signs[kind] * amount
        merchant = batches[bid][1]
        if kind == 'hold':
            closing[merchant] += amount
        elif kind == 'release':
            closing[merchant] -= amount
    banks = []
    for r in read(files, 'bank'):
        day = date.fromisoformat(r['date'])
        if day <= cutoff:
            banks.append((r['id'], r['pool'], day, int(r['cents']),
                          set(r['eligible'].split('|')) if r['eligible'] else set(),
                          tuple(sorted(r['memo'].split('|'))) if r['memo'] else None))
    return batches, net, closing, banks
