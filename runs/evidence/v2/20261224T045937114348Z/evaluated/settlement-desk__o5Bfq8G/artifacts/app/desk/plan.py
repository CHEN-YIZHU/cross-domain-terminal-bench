"""Local allocation enumeration and the two-lookup contingency plan."""

from functools import lru_cache


class Pool:
    __slots__ = (
        "name",
        "deposits",
        "options",
        "option_masks",
        "assignments",
        "credits",
        "local_merchants",
        "queryable",
        "vec_cache",
        "score_cache",
        "full_mask",
    )

    def __init__(
        self,
        name,
        deposits,
        options,
        assignments,
        credits,
        local_merchants,
    ):
        self.name = name
        self.deposits = deposits
        self.options = options
        self.assignments = assignments
        self.credits = credits
        self.local_merchants = local_merchants
        self.full_mask = (1 << len(assignments)) - 1 if assignments else 0
        self.vec_cache = {}
        self.score_cache = {}

        self.option_masks = []
        for q in range(len(deposits)):
            masks = [0] * len(options[q])
            for ai, choice in enumerate(assignments):
                masks[choice[q]] |= 1 << ai
            self.option_masks.append(masks)
        self.queryable = [
            q for q, masks in enumerate(self.option_masks) if len(masks) > 1
        ]

    def vec(self, mask):
        cached = self.vec_cache.get(mask)
        if cached is not None:
            return cached
        if not mask:
            result = (0,) * len(self.local_merchants)
            self.vec_cache[mask] = result
            self.score_cache[mask] = 0
            return result
        bits = []
        m = mask
        while m:
            low = m & -m
            bits.append(low.bit_length() - 1)
            m ^= low
        vec = list(self.credits[bits[0]])
        for ai in bits[1:]:
            other = self.credits[ai]
            for i, value in enumerate(other):
                if value < vec[i]:
                    vec[i] = value
        result = tuple(vec)
        self.vec_cache[mask] = result
        self.score_cache[mask] = sum(result)
        return result

    def score(self, mask):
        cached = self.score_cache.get(mask)
        if cached is not None:
            return cached
        self.vec(mask)
        return self.score_cache[mask]

    def answers(self, q, mask):
        """Reachable option indices for deposit q within mask, as (sub, option)."""
        out = []
        for k, omask in enumerate(self.option_masks[q]):
            sub = mask & omask
            if sub:
                out.append((sub, k))
        return out


def enumerate_pool(rows, options, batches, merchant_index):
    """Return (assignments, credits) for one pool.

    Each assignment is a tuple of option indices, one per deposit. Each credit
    vector has one entry per merchant in merchant_index.
    """
    n_dep = len(rows)
    n_merchants = len(merchant_index)
    if n_dep == 0:
        return [()], []
    if any(not opts for opts in options):
        return [], []

    batch_bits = {}
    for opts in options:
        for opt in opts:
            for bid in opt:
                if bid not in batch_bits:
                    batch_bits[bid] = len(batch_bits)

    option_bits = []
    option_merchants = []
    for opts in options:
        row_bits = []
        row_mer = []
        for opt in opts:
            bits = 0
            for bid in opt:
                bits |= 1 << batch_bits[bid]
            row_bits.append(bits)
            row_mer.append(batches[opt[0]]["merchant"])
        option_bits.append(row_bits)
        option_merchants.append(row_mer)

    @lru_cache(maxsize=None)
    def solve(i, used):
        if i == n_dep:
            return ((),)
        out = []
        for k, bits in enumerate(option_bits[i]):
            if bits & used:
                continue
            for tail in solve(i + 1, used | bits):
                out.append((k,) + tail)
        return tuple(out)

    assignments = list(solve(0, 0))

    credits = []
    for assignment in assignments:
        vec = [0] * n_merchants
        for q, k in enumerate(assignment):
            idx = merchant_index.get(option_merchants[q][k])
            if idx is not None:
                vec[idx] += rows[q]["cents"]
        credits.append(vec)
    return assignments, credits


def build_pools(bank, options_by_row, batches):
    pool_rows = {}
    for row in bank:
        pool_rows.setdefault(row["pool"], []).append(row)

    pools = {}
    for name in sorted(pool_rows):
        rows = sorted(pool_rows[name], key=lambda r: r["id"])
        options = []
        local_merchants = set()
        for row in rows:
            opts = [tuple(opt) for opt in options_by_row.get(row["id"], [])]
            options.append(opts)
            for opt in opts:
                if opt:
                    local_merchants.add(batches[opt[0]]["merchant"])
        local_merchants = sorted(local_merchants)
        merchant_index = {m: i for i, m in enumerate(local_merchants)}
        assignments, credits = enumerate_pool(rows, options, batches, merchant_index)
        pools[name] = Pool(
            name, rows, options, assignments, credits, local_merchants
        )
    return pools


class ClosingPlanner:
    def __init__(self, all_merchants, active_merchants, pools):
        self.all_merchants = list(all_merchants)
        self.pools = pools
        # Base per merchant from pools with a single fixed assignment.
        self.base_by_merchant = {m: 0 for m in active_merchants}
        self.active = []
        for name in sorted(pools):
            pool = pools[name]
            if len(pool.assignments) > 1:
                self.active.append(pool)
            elif pool.assignments:
                vec = pool.vec(pool.full_mask)
                for m, value in zip(pool.local_merchants, vec):
                    self.base_by_merchant[m] = self.base_by_merchant.get(m, 0) + value
        self.base_score = sum(self.base_by_merchant.values())
        self.initial_state = tuple(pool.full_mask for pool in self.active)
        self.val_cache = {}
        self.stop_cache = {}

    def stop_score(self, state):
        cached = self.stop_cache.get(state)
        if cached is not None:
            return cached
        total = self.base_score
        for pool, mask in zip(self.active, state):
            total += pool.score(mask)
        self.stop_cache[state] = total
        return total

    def pay_dict(self, state):
        out = {m: 0 for m in self.all_merchants}
        for m, value in self.base_by_merchant.items():
            if m in out:
                out[m] = value
        for pool, mask in zip(self.active, state):
            vec = pool.vec(mask)
            for m, value in zip(pool.local_merchants, vec):
                if m in out:
                    out[m] += value
        return out

    def analyse(self, state, remaining):
        key = (state, remaining)
        cached = self.val_cache.get(key)
        if cached is not None:
            return cached
        stop = self.stop_score(state)
        if remaining <= 0:
            result = (stop, None)
            self.val_cache[key] = result
            return result
        best_value = stop
        best_action = None
        for p_idx, pool in enumerate(self.active):
            mask = state[p_idx]
            prefix = state[:p_idx]
            suffix = state[p_idx + 1:]
            for q in pool.queryable:
                groups = pool.answers(q, mask)
                if len(groups) <= 1:
                    continue
                worst = None
                for sub, _k in groups:
                    child = prefix + (sub,) + suffix
                    value, _ = self.analyse(child, remaining - 1)
                    if worst is None or value < worst:
                        worst = value
                        if worst <= best_value:
                            break
                if worst is not None and worst > best_value:
                    best_value = worst
                    best_action = (p_idx, q)
        result = (best_value, best_action)
        self.val_cache[key] = result
        return result

    def build_tree(self, state, remaining):
        _, action = self.analyse(state, remaining)
        if action is None:
            return {"pay": self.pay_dict(state)}
        p_idx, q = action
        pool = self.active[p_idx]
        mask = state[p_idx]
        prefix = state[:p_idx]
        suffix = state[p_idx + 1:]
        branches = []
        for sub, k in pool.answers(q, mask):
            child = prefix + (sub,) + suffix
            branches.append(
                {
                    "batches": list(pool.options[q][k]),
                    "then": self.build_tree(child, remaining - 1),
                }
            )
        return {"ask": pool.deposits[q]["id"], "branches": branches}

    def plan(self):
        return self.build_tree(self.initial_state, 2)

    def unqueried(self):
        return self.pay_dict(self.initial_state)


def collect_options(pools):
    """Distinct batch sets that occur in at least one feasible local assignment."""
    result = {}
    for name in sorted(pools):
        pool = pools[name]
        used = [set() for _ in pool.deposits]
        for assignment in pool.assignments:
            for q, k in enumerate(assignment):
                used[q].add(k)
        for q, row in enumerate(pool.deposits):
            result[row["id"]] = [
                list(pool.options[q][k]) for k in sorted(used[q])
            ]
    return result


def active_merchant_list(bank, options_by_row, batches):
    names = set()
    for row in bank:
        for opt in options_by_row.get(row["id"], []):
            if opt:
                names.add(batches[opt[0]]["merchant"])
    return sorted(names)
