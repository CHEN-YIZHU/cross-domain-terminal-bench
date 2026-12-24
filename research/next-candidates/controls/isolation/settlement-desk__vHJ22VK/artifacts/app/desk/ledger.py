import csv
from io import StringIO

def read(files, name):
    return list(csv.DictReader(StringIO(files[name+'.csv'])))

def totals(files):
    # Legacy cut: assumes exports contain only one row per event.
    net = {b['id']:0 for b in read(files, 'batches')}
    for r in read(files, 'transactions'):
        amount = int(r['cents'])
        net[r['batch']] += amount if r['kind']=='sale' else -amount
    return net
