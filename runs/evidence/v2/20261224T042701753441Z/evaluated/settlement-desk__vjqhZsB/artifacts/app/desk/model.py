"""Per-pool feasible-allocation model.

Each pool is independent: a local assignment maps every included deposit of
the pool to exactly one candidate batch set (one or two whole batches of a
single merchant), with every batch consumed at most once.  Because pools share
no constraints, the set of globally feasible assignments is the Cartesian
product of the local sets, so every local fact below is also globally true.
"""

from .books import reconstruct


class PoolModel:
    """All locally feasible allocations for one independent pool."""

    __slots__ = ('deps', 'cands', 'opt_merchant', 'assignments', 'full',
                 'answer_groups', 'merchants', 'credit', 'cache')

    def __init__(self, books, deposits):
        self.deps = []
        self.cands = []
        self.opt_merchant = []
        for dep in sorted(deposits, key=lambda d: d.id):
            opts = []
            merchant_of = {}
            for opt in books.candidates.get(dep.id, ()):
                if not opt or opt in merchant_of:
                    continue
                merchant_of[opt] = books.batches[opt[0]].merchant
                opts.append(opt)
            if not opts:
                # A row with no candidate cannot be explained; keep it visible
                # to the caller but out of the constraint system.
                continue
            opts.sort()
            self.deps.append(dep)
            self.cands.append(opts)
            self.opt_merchant.append(merchant_of)
        self.assignments = []
        self.full = 0
        self.answer_groups = []
        self.merchants = []
        self.credit = []
        self.cache = {}
        self._build()

    # ------------------------------------------------------------------
    def _build(self):
        n = len(self.deps)
        if n == 0:
            self.assignments = [()]
            self.full = 1
            self.answer_groups = []
            self.merchants = []
            self.credit = [()]
            return

        batch_ids = sorted({b for opts in self.cands for opt in opts for b in opt})
        bit = {b: i for i, b in enumerate(batch_ids)}
        options = []
        for opts in self.cands:
            row = []
            for opt in opts:
                mask = 0
                for b in opt:
                    mask |= 1 << bit[b]
                row.append((opt, mask))
            options.append(row)

        memo = {}

        def solve(i, used):
            key = (i, used)
            cached = memo.get(key)
            if cached is not None:
                return cached
            if i == n:
                out = [()]
            else:
                out = []
                for opt, omask in options[i]:
                    if omask & used:
                        continue
                    for rest in solve(i + 1, used | omask):
                        out.append((opt,) + rest)
            memo[key] = out
            return out

        assignments = solve(0, 0)
        if not assignments:
            # Defensive: the contract guarantees every pool is feasible.
            assignments = [tuple(opts[0] for opts in self.cands)]
        self.assignments = assignments
        self.full = (1 << len(assignments)) - 1

        groups = []
        for i in range(n):
            mapping = {}
            for a, asg in enumerate(assignments):
                ans = asg[i]
                mapping[ans] = mapping.get(ans, 0) | (1 << a)
            groups.append([(ans, mapping[ans]) for ans in sorted(mapping)])
        self.answer_groups = groups

        merchants = sorted({self.opt_merchant[i][opt]
                            for i in range(n) for opt in self.cands[i]})
        self.merchants = merchants
        midx = {m: j for j, m in enumerate(merchants)}
        credit = []
        for asg in assignments:
            row = [0] * len(merchants)
            for i, opt in enumerate(asg):
                row[midx[self.opt_merchant[i][opt]]] += self.deps[i].cents
            credit.append(tuple(row))
        self.credit = credit

    # ------------------------------------------------------------------
    def value(self, subset):
        """(sum of per-merchant minima, per-merchant minima) for `subset`."""
        cached = self.cache.get(subset)
        if cached is not None:
            return cached
        k = len(self.merchants)
        mins = [None] * k
        s = subset
        while s:
            lsb = s & -s
            row = self.credit[lsb.bit_length() - 1]
            s ^= lsb
            for j in range(k):
                v = row[j]
                if mins[j] is None or v < mins[j]:
                    mins[j] = v
        out = tuple(0 if v is None else v for v in mins)
        res = (sum(out), out)
        self.cache[subset] = res
        return res

    def groups(self, subset, index):
        """(answer, assignment subset) for every answer still reachable."""
        out = []
        for ans, mask in self.answer_groups[index]:
            hit = mask & subset
            if hit:
                out.append((ans, hit))
        return out


def build_models(files):
    books = reconstruct(files)
    by_pool_deps = {}
    for dep in books.deposits:
        by_pool_deps.setdefault(dep.pool, []).append(dep)
    pool_names = sorted(set(by_pool_deps) |
                        {b.pool for b in books.batches.values()})
    models = {p: PoolModel(books, by_pool_deps.get(p, ())) for p in pool_names}
    return books, models
