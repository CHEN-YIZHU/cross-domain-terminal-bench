"""Possible allocations of each included deposit to whole eligible batches.

Deposits in different pools are independent, so all evidence is enumerated one
pool at a time.  For every pool we keep:

* ``rows``           -- the included deposits of the pool, in id order,
* ``assignments``    -- every feasible combination of one batch set per deposit
                        using each batch at most once,
* ``option_batches`` -- the distinct feasible batch sets per deposit,
* ``option_merchants`` -- the merchant credited by each of those sets,
* ``option_masks``   -- for each option, the bitmask of assignments using it.
"""

from __future__ import annotations

from itertools import combinations

from .dates import window_end


class Pool(object):
    """The feasible local allocations of one pool."""

    __slots__ = (
        "name",
        "rows",
        "assignments",
        "option_batches",
        "option_merchants",
        "option_masks",
        "merchants",
        "vectors",
        "full_mask",
    )

    def __init__(self, name):
        self.name = name
        self.rows = []
        self.assignments = []
        self.option_batches = []
        self.option_merchants = []
        self.option_masks = []
        self.merchants = []
        self.vectors = []
        self.full_mask = 0


def _window_resolver(holidays):
    memo = {}

    def resolve(start):
        end = memo.get(start)
        if end is None:
            end = window_end(start, holidays, 2)
            memo[start] = end
        return end

    return resolve


def _valid_set(ids, row, book, end_of_window):
    """Check one proposed batch set against every eligibility rule."""
    if len(ids) not in (1, 2):
        return None
    seen = set()
    pool = row["pool"]
    nets = book.net
    batches = book.batch_by_id
    allowed = set(row["eligible"])
    merchant = None
    total = 0
    for bid in ids:
        if bid in seen:
            return None
        seen.add(bid)
        batch = batches.get(bid)
        if batch is None:
            return None
        if batch["pool"] != pool:
            return None
        if bid not in allowed:
            return None
        start = batch["date"]
        if row["date"] < start or row["date"] > end_of_window(start):
            return None
        if merchant is None:
            merchant = batch["merchant"]
        elif batch["merchant"] != merchant:
            return None
        total += nets.get(bid, 0)
    if total != row["cents"]:
        return None
    return merchant


def _candidate_sets(row, book, end_of_window):
    """All unordered one- or two-batch sets that explain an unmemoed deposit."""
    pool = row["pool"]
    cents = row["cents"]
    nets = book.net
    batches = book.batch_by_id
    allowed = []
    seen = set()
    for bid in row["eligible"]:
        if bid in seen:
            continue
        seen.add(bid)
        batch = batches.get(bid)
        if batch is None:
            continue
        if batch["pool"] != pool:
            continue
        start = batch["date"]
        if row["date"] < start or row["date"] > end_of_window(start):
            continue
        allowed.append(bid)
    allowed.sort()

    out = []
    for bid in allowed:
        if nets.get(bid) == cents:
            out.append(((bid,), batches[bid]["merchant"]))
    for first, second in combinations(allowed, 2):
        if batches[first]["merchant"] != batches[second]["merchant"]:
            continue
        if nets.get(first, 0) + nets.get(second, 0) != cents:
            continue
        out.append(((first, second), batches[first]["merchant"]))
    return out


def _normalise(row, book, end_of_window):
    """The distinct feasible batch sets for one deposit, deduplicated and sorted."""
    if row["memo"] is not None:
        ids = []
        seen = set()
        for bid in row["memo"]:
            if bid in seen:
                continue
            seen.add(bid)
            ids.append(bid)
        merchant = _valid_set(ids, row, book, end_of_window)
        if merchant is None:
            return []
        return [(tuple(sorted(ids)), merchant)]
    found = _candidate_sets(row, book, end_of_window)
    unique = {}
    for ids, merchant in found:
        unique[tuple(sorted(ids))] = merchant
    return sorted(unique.items())


def _enumerate(option_masks):
    """Every choice of one option per row that consumes each batch at most once.

    ``option_masks`` holds, for each row, a list of ``(batch_mask, index)``.
    """
    count = len(option_masks)
    order = sorted(range(count), key=lambda i: (len(option_masks[i]), i))
    chosen = [0] * count
    out = []
    full = (1 << count) - 1

    def walk(depth, used):
        if depth == count:
            out.append(tuple(chosen))
            return
        row_index = order[depth]
        rest = order[depth + 1:]
        for batch_mask, option_index in option_masks[row_index]:
            if batch_mask & used:
                continue
            blocked = used | batch_mask
            viable = True
            for other in rest:
                has = False
                for other_mask, _other_index in option_masks[other]:
                    if not (other_mask & blocked):
                        has = True
                        break
                if not has:
                    viable = False
                    break
            if not viable:
                continue
            chosen[row_index] = option_index
            walk(depth + 1, blocked)
        chosen[row_index] = 0

    walk(0, 0)
    return out


def build_pools(book):
    """Enumerate the evidence of every pool that holds included deposits."""
    end_of_window = _window_resolver(book.holidays)

    by_pool = {}
    for row in book.banks:
        by_pool.setdefault(row["pool"], []).append(row)

    pools = []
    for pool_name in sorted(by_pool):
        pool = Pool(pool_name)
        rows = sorted(by_pool[pool_name], key=lambda r: r["id"])
        pool.rows = rows

        raw = [_normalise(row, book, end_of_window) for row in rows]

        # Map batch ids of this pool to bit positions for cheap disjointness.
        bits = {}
        for options in raw:
            for ids, _merchant in options:
                for bid in ids:
                    if bid not in bits:
                        bits[bid] = len(bits)
        indexed = []
        for options in raw:
            entry = []
            for position, (ids, _merchant) in enumerate(options):
                mask = 0
                for bid in ids:
                    mask |= 1 << bits[bid]
                entry.append((mask, position))
            indexed.append(entry)

        assignments = _enumerate(indexed)
        if not assignments:
            # The contract guarantees at least one feasible local assignment;
            # stay defensive and expose no evidence if a pool is impossible.
            pool.assignments = []
            pool.option_batches = [[] for _ in rows]
            pool.option_merchants = [[] for _ in rows]
            pool.option_masks = [[] for _ in rows]
            pool.merchants = []
            pool.vectors = []
            pool.full_mask = 0
            pools.append(pool)
            continue
        alive = [set() for _ in rows]
        for assignment in assignments:
            for i, choice in enumerate(assignment):
                alive[i].add(choice)

        option_batches = []
        option_merchants = []
        option_masks = []
        remaps = []
        for i, options in enumerate(raw):
            keep = [j for j in range(len(options)) if j in alive[i]]
            remap = {}
            for position, j in enumerate(keep):
                remap[j] = position
            remaps.append(remap)
            masks = [0] * len(keep)
            for index, assignment in enumerate(assignments):
                masks[remap[assignment[i]]] |= 1 << index
            option_batches.append([options[j][0] for j in keep])
            option_merchants.append([options[j][1] for j in keep])
            option_masks.append(masks)
        pool.option_batches = option_batches
        pool.option_merchants = option_merchants
        pool.option_masks = option_masks
        assignments = [
            tuple(remaps[i][choice] for i, choice in enumerate(assignment))
            for assignment in assignments
        ]
        pool.assignments = assignments

        involved = []
        mark = set()
        for merchants in option_merchants:
            for merchant in merchants:
                if merchant not in mark:
                    mark.add(merchant)
                    involved.append(merchant)
        pool.merchants = sorted(involved)

        slot = {merchant: i for i, merchant in enumerate(pool.merchants)}
        vectors = []
        for assignment in assignments:
            amounts = [0] * len(pool.merchants)
            for i, choice in enumerate(assignment):
                amounts[slot[option_merchants[i][choice]]] += rows[i]["cents"]
            vectors.append(tuple(amounts))
        pool.vectors = vectors
        pool.full_mask = (1 << len(assignments)) - 1
        pools.append(pool)
    return pools
