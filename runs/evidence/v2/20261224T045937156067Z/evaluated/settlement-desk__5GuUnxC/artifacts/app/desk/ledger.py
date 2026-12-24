"""Reconstruct the contractual ledger at the export cutoff."""
import csv
from io import StringIO
from datetime import date, timedelta


def read(files, name):
    return list(csv.DictReader(StringIO(files[name + '.csv'])))


def reconstruct(files):
    cutoff = date.fromisoformat(read(files, 'close')[0]['cutoff'])
    holidays = {date.fromisoformat(r['date']) for r in read(files, 'holidays')}
    closing = {r['merchant']: int(r['opening']) for r in read(files, 'merchants')}
    batches = {}
    deadlines = {}
    for row in read(files, 'batches'):
        day = date.fromisoformat(row['date'])
        if day > cutoff:
            continue
        batches[row['id']] = row
        end = day
        count = 0
        while count < 2:
            end += timedelta(days=1)
            if end.weekday() < 5 and end not in holidays:
                count += 1
        deadlines[row['id']] = (day, end)
    net = dict.fromkeys(batches, 0)
    winners = {}
    for name in ('transactions', 'refunds', 'reserves'):
        for row in read(files, name):
            if date.fromisoformat(row['received']) > cutoff:
                continue
            revision = int(row['revision'])
            old = winners.get(row['id'])
            if old is None or revision > old[0]:
                winners[row['id']] = (revision, row)
    for _, row in winners.values():
        batch = row['batch']
        if (row['status'] != 'posted' or batch not in batches
                or date.fromisoformat(row['date']) > cutoff):
            continue
        amount = int(row['cents'])
        kind = row['kind']
        net[batch] += amount if kind in ('sale', 'release') else -amount
        if kind in ('hold', 'release'):
            closing[batches[batch]['merchant']] += amount if kind == 'hold' else -amount
    banks = []
    for row in read(files, 'bank'):
        day = date.fromisoformat(row['date'])
        if day <= cutoff:
            banks.append(row)
    return net, closing, batches, deadlines, banks
