from .ledger import totals
from .legacy import allocate

def settle(files):
    return allocate(files, totals(files))
