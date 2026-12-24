"""Enumerate feasible local allocations and evaluate merchant minima."""


class PoolModel(object):
    """All feasible assignment evidence for one pool."""

    __slots__ = (
        "pool",
        "rows",
        "row_cents",
        "assignments",
        "merchants",
        "answer_options",
        "answer_masks",
        "full_mask",
        "_buckets",
        "_total_cache",
        "_value_cache",
        "_split_cache",
        "_gain_cache",
    )

    def __init__(self, pool, rows, row_cents, candidates, batch_merchant):
        self.pool = pool
        self.rows = list(rows)
        self.row_cents = dict(row_cents)
        nrows = len(self.rows)

        # Candidate batch sets per row, as pool-local batch bitmasks.
        row_cands = []
        bit_of = {}
        for rid in self.rows:
            opts = []
            seen = set()
            for cand in candidates.get(rid, ()):
                key = tuple(sorted(cand))
                if key in seen or not key or len(key) > 2:
                    continue
                seen.add(key)
                if any(b not in batch_merchant for b in key):
                    continue
                mask = 0
                for b in key:
                    bit = bit_of.get(b)
                    if bit is None:
                        bit = len(bit_of)
                        bit_of[b] = bit
                    mask |= 1 << bit
                opts.append((key, mask))
            opts.sort(key=lambda item: item[0])
            row_cands.append(opts)

        # Memoised feasibility of remaining rows given used batches.
        feasible_cache = {}

        def feasible(idx, used):
            if idx == nrows:
                return True
            key = (idx, used)
            cached = feasible_cache.get(key)
            if cached is not None:
                return cached
            result = False
            for _key, mask in row_cands[idx]:
                if mask & used:
                    continue
                if feasible(idx + 1, used | mask):
                    result = True
                    break
            feasible_cache[key] = result
            return result

        assignments = []
        chosen = []

        def dfs(idx, used):
            if idx == nrows:
                assignments.append(tuple(chosen))
                return
            for opt_key, mask in row_cands[idx]:
                if mask & used:
                    continue
                if not feasible(idx + 1, used | mask):
                    continue
                chosen.append(opt_key)
                dfs(idx + 1, used | mask)
                chosen.pop()

        if feasible(0, 0):
            dfs(0, 0)
        self.assignments = assignments
        self.full_mask = (1 << len(assignments)) - 1

        # Distinct answers reachable in at least one feasible assignment.
        options = {rid: set() for rid in self.rows}
        for asg in assignments:
            for idx, cand in enumerate(asg):
                options[self.rows[idx]].add(cand)
        self.answer_options = {rid: tuple(sorted(opts)) for rid, opts in options.items()}

        answer_masks = {}
        for pos, rid in enumerate(self.rows):
            per = {cand: 0 for cand in self.answer_options[rid]}
            for i, asg in enumerate(assignments):
                per[asg[pos]] |= 1 << i
            answer_masks[rid] = per
        self.answer_masks = answer_masks

        # Per-merchant credited deposits for each feasible assignment.
        merchants = set()
        per_assign = []
        for asg in assignments:
            totals = {}
            for idx, cand in enumerate(asg):
                rid = self.rows[idx]
                merchant = batch_merchant.get(cand[0], "") if cand else ""
                totals[merchant] = totals.get(merchant, 0) + self.row_cents[rid]
            per_assign.append(totals)
            merchants.update(totals)
        for opts in row_cands:
            for key, _mask in opts:
                if key:
                    merchants.add(batch_merchant.get(key[0], ""))
        self.merchants = sorted(merchants)

        # For each merchant, ascending (credited amount, assignment bitmask)
        # buckets so that a subset minimum is found in a few mask tests.
        buckets = []
        for merchant in self.merchants:
            by_value = {}
            for i, totals in enumerate(per_assign):
                value = totals.get(merchant, 0)
                by_value[value] = by_value.get(value, 0) | (1 << i)
            buckets.append(tuple(sorted(by_value.items())))
        self._buckets = tuple(buckets)

        self._total_cache = {}
        self._value_cache = {}
        self._split_cache = {}
        self._gain_cache = {}

    def _merchant_mins(self, mask):
        out = []
        for buckets in self._buckets:
            lowest = 0
            for value, bits in buckets:
                if bits & mask:
                    lowest = value
                    break
            out.append(lowest)
        return out

    def total(self, mask):
        cached = self._total_cache.get(mask)
        if cached is None:
            cached = sum(self._merchant_mins(mask))
            self._total_cache[mask] = cached
        return cached

    def value(self, mask):
        """Per-merchant safe maxima within a consistent assignment subset."""
        cached = self._value_cache.get(mask)
        if cached is not None:
            return cached
        mins = self._merchant_mins(mask)
        result = {merchant: mins[j] for j, merchant in enumerate(self.merchants)}
        self._value_cache[mask] = result
        return result

    def splits(self, mask, rid):
        """Reachable answers for a row given a consistent subset."""
        key = (mask, rid)
        cached = self._split_cache.get(key)
        if cached is not None:
            return cached
        per = self.answer_masks.get(rid)
        branches = ()
        if per:
            found = []
            for cand in self.answer_options.get(rid, ()):
                sub = mask & per[cand]
                if sub:
                    found.append((cand, sub))
            branches = tuple(found)
        self._split_cache[key] = branches
        return branches

    def gain_one(self, mask):
        """Best worst-case total gain from one more query in this pool.

        Returns (gain, row_id or None); gain is never negative since stopping
        early is always allowed.
        """
        cached = self._gain_cache.get(mask)
        if cached is not None:
            return cached
        cur = self.total(mask)
        best = 0
        best_row = None
        for rid in self.rows:
            branches = self.splits(mask, rid)
            if len(branches) < 2:
                continue
            worst = None
            for _cand, sub in branches:
                value = self.total(sub)
                if worst is None or value < worst:
                    worst = value
            delta = worst - cur
            if delta > best:
                best = delta
                best_row = rid
        result = (best, best_row)
        self._gain_cache[mask] = result
        return result

    def options_for(self, rid):
        seen = set()
        listed = []
        for cand in self.answer_options.get(rid, ()):
            key = tuple(sorted(cand))
            if key in seen:
                continue
            seen.add(key)
            listed.append(list(key))
        return listed
