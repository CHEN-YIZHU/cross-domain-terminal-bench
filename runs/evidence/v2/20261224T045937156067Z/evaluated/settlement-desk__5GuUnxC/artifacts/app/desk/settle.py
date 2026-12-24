"""Pure, cutoff-aware closing callback."""
from .ledger import reconstruct
from .planner import Pool, plan


def settle(files):
    net, closing, batches, deadlines, banks = reconstruct(files)
    merchants = sorted(closing)
    pool_batches = {}
    for batch, row in batches.items():
        pool_batches.setdefault(row['pool'], {})[batch] = row
    pool_banks = {}
    for row in banks:
        pool_banks.setdefault(row['pool'], []).append(row)
    pools = [Pool(pool_batches.get(name, {}), pool_banks.get(name, []),
                  net, deadlines, merchants)
             for name in sorted(set(pool_batches) | set(pool_banks))]
    unqueried, options, tree = plan(pools, merchants)
    return {'net': net, 'closing': closing, 'unqueried': unqueried,
            'options': options, 'plan': tree}
