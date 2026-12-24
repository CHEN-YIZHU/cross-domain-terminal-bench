"""Turn the reconstructed book into per-pool allocation problems."""

from itertools import combinations

from .books import window_end


class Pool(object):
    """One independent settlement pool."""

    def __init__(self, name):
        self.name = name
        self.rows = []          # bank ids in stable order
        self.row_cents = []     # deposit cents per row
        self.row_merchant = []  # per row: candidate tuple -> merchant
        self.row_groups = []    # per row: list of (candidate, mask of assignments)
        self.assignments = []   # list of tuples, one candidate per row
        self.credits = []       # per assignment: dict merchant -> cents
        self.merchants = []     # merchants that can be credited in this pool
        self.full_mask = 0


def _candidate_sets(book, row, pool_batches):
    """Every batch set (one or two whole batches) that could explain a deposit."""
    net = book.net
    batches = book.batches
    eligible = set(x.strip() for x in row["eligible"].split("|") if x.strip())
    memo = None
    if row["memo"].strip():
        memo = tuple(sorted(set(x.strip() for x in row["memo"].split("|") if x.strip())))

    deposit = row["cents"]
    when = row["date"]

    usable = []
    for batch_id in sorted(pool_batches):
        if batch_id not in eligible:
            continue
        info = batches[batch_id]
        if info[2] > when:
            continue
        if when > window_end(info[2], book.holidays):
            continue
        usable.append(batch_id)

    found = set()
    if memo is not None:
        if 1 <= len(memo) <= 2 and all(b in usable for b in memo):
            found.add(memo)
    else:
        for size in (1, 2):
            for combo in combinations(usable, size):
                found.add(tuple(sorted(combo)))

    out = []
    for candidate in found:
        if len({batches[b][1] for b in candidate}) != 1:
            continue
        if sum(net[b] for b in candidate) != deposit:
            continue
        out.append(candidate)
    return sorted(out)


def _assignments(row_candidates):
    """All ways to explain every row with pairwise disjoint batch sets."""
    count = len(row_candidates)
    order = sorted(range(count), key=lambda r: (len(row_candidates[r]), r))
    picked = [None] * count
    results = []

    def feasible(used, start):
        for k in range(start, count):
            row = order[k]
            for candidate in row_candidates[row]:
                if not any(batch in used for batch in candidate):
                    return True
            return False
        return True

    def walk(depth, used):
        if depth == count:
            results.append(tuple(picked))
            return
        row = order[depth]
        for candidate in row_candidates[row]:
            if any(batch in used for batch in candidate):
                continue
            picked[row] = candidate
            extended = used | set(candidate)
            if feasible(extended, depth + 1):
                walk(depth + 1, extended)
            picked[row] = None

    walk(0, frozenset())
    results.sort()
    return results


def build_pools(book):
    """Group included deposits into pools and enumerate their allocations."""
    pool_batches = {}
    for batch_id, info in book.batches.items():
        pool_batches.setdefault(info[0], []).append(batch_id)

    pool_rows = {}
    for row in book.bank:
        pool_rows.setdefault(row["pool"], []).append(row)

    names = set(pool_batches) | set(pool_rows)
    pools = []
    for name in sorted(names):
        pool = Pool(name)
        batch_ids = pool_batches.get(name, [])
        rows = sorted(pool_rows.get(name, []), key=lambda r: r["id"])

        row_candidates = []
        for row in rows:
            row_candidates.append(_candidate_sets(book, row, batch_ids))

        assignments = _assignments(row_candidates)
        pool.assignments = assignments
        pool.rows = [row["id"] for row in rows]
        pool.row_cents = [row["cents"] for row in rows]

        pool_merchants = set()
        row_merchant = []
        for r in range(len(rows)):
            mapping = {}
            for candidate in row_candidates[r]:
                mapping[candidate] = book.batches[candidate[0]][1]
            row_merchant.append(mapping)
            pool_merchants.update(mapping.values())
        pool.merchants = sorted(pool_merchants)
        pool.row_merchant = row_merchant

        credits = []
        for assignment in assignments:
            credit = {}
            for r, candidate in enumerate(assignment):
                merchant = row_merchant[r][candidate]
                credit[merchant] = credit.get(merchant, 0) + pool.row_cents[r]
            credits.append(credit)
        pool.credits = credits

        groups = []
        for r in range(len(rows)):
            by_answer = {}
            for index, assignment in enumerate(assignments):
                by_answer.setdefault(assignment[r], 0)
                by_answer[assignment[r]] |= 1 << index
            groups.append(sorted(by_answer.items()))
        pool.row_groups = groups
        pool.full_mask = (1 << len(assignments)) - 1
        pools.append(pool)
    return pools
