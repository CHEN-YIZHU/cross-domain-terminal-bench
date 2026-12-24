"""Reconstruct the contractual books from as-of export histories."""
import csv
from datetime import date, timedelta
from io import StringIO


def read(files, name):
    return list(csv.DictReader(StringIO(files[name + '.csv'])))


def reconstruct(files):
    cutoff = date.fromisoformat(read(files, 'close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in read(files, 'holidays')}
    closing = {r['merchant']: int(r['opening']) for r in read(files, 'merchants')}
    batches = {}
    for row in read(files, 'batches'):
        day = date.fromisoformat(row['date'])
        if day <= cutoff:
            end, remaining = day, 2
            while remaining:
                end += timedelta(days=1)
                if end.weekday() < 5 and end not in holidays:
                    remaining -= 1
            batches[row['id']] = (row['pool'], row['merchant'], day, end)
    net = dict.fromkeys(batches, 0)
    latest = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for row in read(files, name):
            if date.fromisoformat(row['received']) > cutoff:
                continue
            key, revision = row['id'], int(row['revision'])
            if key not in latest or revision > latest[key][0]:
                latest[key] = (revision, row)
    for _, row in latest.values():
        batch = row['batch']
        if (row['status'] != 'posted' or batch not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        amount, kind = int(row['cents']), row['kind']
        net[batch] += amount if kind in ('sale', 'release') else -amount
        if kind in ('hold', 'release'):
            closing[batches[batch][1]] += amount if kind == 'hold' else -amount
    bank = []
    for row in read(files, 'bank'):
        day = date.fromisoformat(row['date'])
        if day <= cutoff:
            bank.append((row['id'], row['pool'], day, int(row['cents']),
                         set(row['eligible'].split('|')) if row['eligible'] else set(),
                         tuple(sorted(row['memo'].split('|'))) if row['memo'] else None))
    return net, closing, batches, bank
