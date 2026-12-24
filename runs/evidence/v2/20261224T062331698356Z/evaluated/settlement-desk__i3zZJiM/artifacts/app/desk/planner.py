"""Feasible allocations, safe payments, and the adaptive two-lookup plan.

The book splits into independent pools: batches and deposits never constrain
each other across pools.  Inside a pool a *local assignment* maps each included
deposit to the one or two whole batches that explain it, with every batch used
at most once.  Full feasible assignments are exactly the Cartesian product of
the local ones, so per merchant safe amounts add up across pools.
"""


class Pool(object):
    """One independent pool: deposits, feasible assignments and derived views."""

    __slots__ = (
        "name",
        "deposit_ids",
        "cents",
        "candidates",
        "assignments",
        "credits",
        "merchants",
        "groups",
        "base",
        "_memo",
    )

    def __init__(self, name):
        self.name = name
        self.deposit_ids = []
        self.cents = {}
        self.candidates = {}
        self.assignments = []
        self.credits = []
        self.merchants = []
        self.groups = {}
        self.base = (0, {})
        self._memo = {}

    def value(self, indices):
        """(sum of per-merchant minima, minima map) over the given assignments.

        A merchant missing from a minima map simply has a zero minimum there.
        """
        cached = self._memo.get(indices)
        if cached is not None:
            return cached
        if not indices:
            result = (0, {})
            self._memo[indices] = result
            return result
        mins = dict(self.credits[indices[0]])
        for index in indices[1:]:
            credit = self.credits[index]
            for merchant in mins:
                amount = credit.get(merchant)
                if amount is None:
                    mins[merchant] = 0
                elif amount < mins[merchant]:
                    mins[merchant] = amount
        total = 0
        for amount in mins.values():
            total += amount
        result = (total, mins)
        self._memo[indices] = result
        return result

    def full_indices(self):
        return tuple(range(len(self.assignments)))


def _enumerate(deposit_ids, candidates, batch_ids):
    """All mappings deposit -> candidate set using each batch at most once.

    Batches are packed into bitmasks and a backward pass keeps only the used
    masks from which the remaining deposits can still be placed, so hopeless
    partial assignments are pruned instead of enumerated.
    """
    order = sorted(deposit_ids, key=lambda d: (len(candidates[d]), d))
    count = len(order)
    if not count:
        return []
    bit = {bid: 1 << index for index, bid in enumerate(batch_ids)}
    options = []
    for did in order:
        entry = []
        for option in candidates[did]:
            mask = 0
            for batch in option:
                mask |= bit[batch]
            entry.append((option, mask))
        options.append(entry)

    # masks_here[position]: used masks reachable before placing order[position]
    masks_here = [set() for _ in range(count + 1)]
    masks_here[0].add(0)
    for position in range(count):
        current = masks_here[position]
        nxt = masks_here[position + 1]
        for used in current:
            for _option, mask in options[position]:
                if not (used & mask):
                    nxt.add(used | mask)

    # good[position]: usable masks at this point from which the rest fits
    good = [None] * (count + 1)
    good[count] = None  # anything fits when no deposits remain
    for position in range(count - 1, -1, -1):
        following = good[position + 1]
        allowed = set()
        for used in masks_here[position]:
            for _option, mask in options[position]:
                if used & mask:
                    continue
                combined = used | mask
                if following is None or combined in following:
                    allowed.add(used)
                    break
        good[position] = allowed

    out = []

    def walk(position, used, current):
        if position == count:
            out.append(dict(current))
            return
        did = order[position]
        allowed = good[position + 1]
        for option, mask in options[position]:
            if used & mask:
                continue
            combined = used | mask
            if allowed is not None and combined not in allowed:
                continue
            current[did] = option
            walk(position + 1, combined, current)
            del current[did]

    walk(0, 0, {})
    return out


def _candidates(row, pool_batches, batch_info):
    """Feasible batch sets (one or two, one merchant) for one deposit row."""
    cents = row["cents"]
    day = row["date"]
    in_window = set()
    for bid in row["eligible"]:
        info = batch_info.get(bid)
        if info is None or info["pool"] != row["pool"]:
            continue
        if info["date"] > day or day > info["window_end"]:
            continue
        in_window.add(bid)
    usable = sorted(b for b in pool_batches if b in in_window)

    found = set()
    for bid in usable:
        if batch_info[bid]["net"] == cents:
            found.add((bid,))
    total = len(usable)
    for i in range(total):
        first = usable[i]
        info_first = batch_info[first]
        first_net = info_first["net"]
        for j in range(i + 1, total):
            second = usable[j]
            info_second = batch_info[second]
            if info_first["merchant"] != info_second["merchant"]:
                continue
            if first_net + info_second["net"] == cents:
                found.add((first, second))

    memo = row["memo"]
    if memo is not None:
        # A memo states the exact unordered batch list for this deposit.
        wanted = sorted(set(memo))
        found = {candidate for candidate in found if list(candidate) == wanted}
    return sorted(found, key=lambda c: (len(c), c))


def make_pools(batch_info, bank_rows):
    """Group the included records by pool and enumerate feasible assignments."""
    sections = {}
    for bid in batch_info:
        pool_name = batch_info[bid]["pool"]
        sections.setdefault(pool_name, {"batches": [], "deposits": []})
        sections[pool_name]["batches"].append(bid)
    for row in bank_rows:
        sections.setdefault(row["pool"], {"batches": [], "deposits": []})
        sections[row["pool"]]["deposits"].append(row)

    pools = []
    for pool_name in sorted(sections):
        section = sections[pool_name]
        batch_ids = list(section["batches"])
        merchant_of = {bid: batch_info[bid]["merchant"] for bid in batch_ids}

        pool = Pool(pool_name)
        seen_merchants = set()
        for bid in batch_ids:
            merchant = merchant_of[bid]
            if merchant not in seen_merchants:
                seen_merchants.add(merchant)
                pool.merchants.append(merchant)

        for row in sorted(section["deposits"], key=lambda r: r["id"]):
            options = _candidates(row, batch_ids, batch_info)
            if not options:
                continue
            did = row["id"]
            pool.deposit_ids.append(did)
            pool.cents[did] = row["cents"]
            pool.candidates[did] = options

        if pool.deposit_ids:
            pool.assignments = _enumerate(pool.deposit_ids, pool.candidates, batch_ids)
            # A well-formed book always has a feasible reading.  If the exports
            # disagree, keep the largest consistent set of deposits we can find
            # rather than silently pretending everything is explained.
            while not pool.assignments and pool.deposit_ids:
                drop = min(
                    pool.deposit_ids,
                    key=lambda d: (len(pool.candidates[d]), d),
                )
                pool.deposit_ids.remove(drop)
                del pool.candidates[drop]
                del pool.cents[drop]
                pool.assignments = _enumerate(
                    pool.deposit_ids, pool.candidates, batch_ids
                )
        else:
            pool.assignments = [{}]
        if not pool.assignments:
            pool.assignments = [{}]

        for assignment in pool.assignments:
            credit = {}
            for did in pool.deposit_ids:
                chosen = assignment.get(did)
                if not chosen:
                    continue
                merchant = merchant_of[chosen[0]]
                credit[merchant] = credit.get(merchant, 0) + pool.cents[did]
            pool.credits.append(credit)

        for did in pool.deposit_ids:
            buckets = {}
            for index, assignment in enumerate(pool.assignments):
                answer = assignment.get(did)
                buckets.setdefault(answer, []).append(index)
            pool.groups[did] = [
                (answer, tuple(indices))
                for answer, indices in sorted(
                    buckets.items(), key=lambda item: (len(item[0]), item[0])
                )
            ]

        pool.base = pool.value(pool.full_indices())
        pools.append(pool)
    return pools


class Planner(object):
    """Picks the adaptive plan with the best worst-case guaranteed payout."""

    def __init__(self, pools, merchants):
        self.pools = pools
        self.by_name = {pool.name: pool for pool in pools}
        self.merchants = list(merchants)

        self.base_map = dict.fromkeys(self.merchants, 0)
        self.base_total = 0
        for pool in pools:
            total, mins = pool.base
            self.base_total += total
            for merchant in pool.merchants:
                self.base_map[merchant] = self.base_map.get(merchant, 0) + mins.get(
                    merchant, 0
                )

        # Best single lookup available in each pool, and that lookup.
        self.one_best = {}
        self.one_choice = {}
        for pool in pools:
            best = pool.base[0]
            choice = None
            for did in pool.deposit_ids:
                if len(pool.groups[did]) < 2:
                    continue
                worst = None
                for _, indices in pool.groups[did]:
                    amount = pool.value(indices)[0]
                    if worst is None or amount < worst:
                        worst = amount
                if worst is not None and worst > best:
                    best = worst
                    choice = did
            self.one_best[pool.name] = best
            self.one_choice[pool.name] = choice

    # -- leaf payouts ---------------------------------------------------
    def pay_map(self, restrictions):
        """Per-merchant safe maxima given the answers pinned in restrictions."""
        acc = dict.fromkeys(self.merchants, 0)
        for pool in self.pools:
            indices = restrictions.get(pool.name)
            if indices is None:
                indices = pool.full_indices()
            for merchant, amount in pool.value(indices)[1].items():
                if amount:
                    acc[merchant] = acc.get(merchant, 0) + amount
        return acc

    # -- best continuation after a first answer -------------------------
    def continuation(self, pool_name, first_deposit, indices):
        pool = self.by_name[pool_name]
        constant = self.base_total - pool.base[0]
        stop = constant + pool.value(indices)[0]
        best = stop
        action = ("stop",)

        for second in pool.deposit_ids:
            if second == first_deposit:
                continue
            buckets = {}
            for index in indices:
                answer = pool.assignments[index].get(second)
                buckets.setdefault(answer, []).append(index)
            if len(buckets) < 2:
                continue
            worst = None
            for bucket in buckets.values():
                amount = pool.value(tuple(bucket))[0]
                if worst is None or amount < worst:
                    worst = amount
            if worst is not None and constant + worst > best:
                best = constant + worst
                action = ("same", second)

        for other in self.pools:
            if other.name == pool_name:
                continue
            gain = self.one_best[other.name] - other.base[0]
            if gain <= 0:
                continue
            second = self.one_choice[other.name]
            if second is None:
                continue
            if stop + gain > best:
                best = stop + gain
                action = ("cross", other.name, second)
        return best, action

    def best_first(self):
        best = self.base_total
        choice = None
        for pool in self.pools:
            for did in pool.deposit_ids:
                if len(pool.groups[did]) < 2:
                    continue
                worst = None
                for _, indices in pool.groups[did]:
                    amount = self.continuation(pool.name, did, indices)[0]
                    if worst is None or amount < worst:
                        worst = amount
                if worst is not None and worst > best:
                    best = worst
                    choice = (pool.name, did)
        return best, choice

    # -- tree -----------------------------------------------------------
    def node_for(self, pool_name, first_deposit, indices):
        _, action = self.continuation(pool_name, first_deposit, indices)
        if action[0] == "stop":
            return {"pay": self.pay_map({pool_name: indices})}
        if action[0] == "same":
            second = action[1]
            pool = self.by_name[pool_name]
            buckets = {}
            for index in indices:
                answer = pool.assignments[index].get(second)
                buckets.setdefault(answer, []).append(index)
            branches = []
            for answer in sorted(buckets, key=lambda a: (len(a), a)):
                restricted = tuple(buckets[answer])
                branches.append(
                    {
                        "batches": list(answer),
                        "then": {"pay": self.pay_map({pool_name: restricted})},
                    }
                )
            return {"ask": second, "branches": branches}

        other_name = action[1]
        second = action[2]
        other = self.by_name[other_name]
        branches = []
        for answer, bucket in other.groups[second]:
            branches.append(
                {
                    "batches": list(answer),
                    "then": {
                        "pay": self.pay_map({pool_name: indices, other_name: bucket})
                    },
                }
            )
        return {"ask": second, "branches": branches}

    def plan(self):
        _, choice = self.best_first()
        if choice is None:
            return {"pay": dict(self.base_map)}
        pool_name, first = choice
        pool = self.by_name[pool_name]
        branches = []
        for answer, indices in pool.groups[first]:
            branches.append(
                {
                    "batches": list(answer),
                    "then": self.node_for(pool_name, first, indices),
                }
            )
        return {"ask": first, "branches": branches}

    def options(self):
        out = {}
        for pool in self.pools:
            for did in pool.deposit_ids:
                out[did] = [list(answer) for answer, _ in pool.groups[did]]
        return out
