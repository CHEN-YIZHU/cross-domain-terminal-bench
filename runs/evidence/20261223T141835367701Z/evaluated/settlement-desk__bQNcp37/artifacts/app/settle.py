"""Settlement desk workpaper and adaptive two-receipt contingency planner."""

from datetime import date, timedelta


class _Expl:
    __slots__ = ("answer", "mask", "merchant")

    def __init__(self, answer, mask, merchant):
        self.answer = answer
        self.mask = mask
        self.merchant = merchant


class _Pool:
    __slots__ = (
        "name",
        "batch_ids",
        "rows",
        "merchants",
        "merchant_index",
        "assignments",
        "answers",
        "credits",
        "answer_masks",
        "full_mask",
        "g_cache",
        "reach_cache",
        "single_cache",
        "answer_g_cache",
    )

    def __init__(self, name, batch_ids, rows, merchants, merchant_index,
                 assignments, answers, credits, answer_masks):
        self.name = name
        self.batch_ids = batch_ids
        self.rows = rows
        self.merchants = merchants
        self.merchant_index = merchant_index
        self.assignments = assignments
        self.answers = answers
        self.credits = credits
        self.answer_masks = answer_masks
        self.full_mask = (1 << len(assignments)) - 1 if assignments else 0
        self.g_cache = {}
        self.reach_cache = {}
        self.single_cache = {}
        self.answer_g_cache = {}


def _pool_g(pool, mask):
    cached = pool.g_cache.get(mask)
    if cached is not None:
        return cached
    m = len(pool.merchants)
    if mask == 0:
        result = ((0,) * m, 0)
        pool.g_cache[mask] = result
        return result

    # Every assignment determines exactly one answer for every row, so the
    # nonempty intersections with a row's answer groups partition the mask.
    # Taking the minimum over the whole mask equals taking the minimum
    # within each group and then the minimum across groups.
    rows = pool.rows
    if rows:
        row_idx = min(
            range(len(rows)), key=lambda r: len(pool.answer_masks[r])
        )
        groups = []
        for amask in pool.answer_masks[row_idx].values():
            sub = mask & amask
            if sub:
                groups.append(sub)
        if len(groups) > 1:
            vec = None
            for sub in groups:
                sv, _ = _pool_g_compute(pool, sub)
                if vec is None:
                    vec = sv
                else:
                    vec = tuple(
                        0 if vec[j] == 0 or sv[j] == 0
                        else (vec[j] if vec[j] < sv[j] else sv[j])
                        for j in range(m)
                    )
            result = (vec, sum(vec))
            pool.g_cache[mask] = result
            return result

    result = _pool_g_compute(pool, mask)
    pool.g_cache[mask] = result
    return result


def _pool_g_compute(pool, mask):
    m = len(pool.merchants)
    mins = [None] * m
    bits = mask
    credits = pool.credits
    while bits:
        lsb = bits & -bits
        idx = lsb.bit_length() - 1
        bits ^= lsb
        cred = credits[idx]
        for j in range(m):
            v = cred[j]
            if mins[j] is None or v < mins[j]:
                mins[j] = v
    vec = tuple(0 if mins[j] is None else mins[j] for j in range(m))
    return (vec, sum(vec))


def _answer_g(pool, answer_masks, ans):
    """Minimum total guaranteed credits over assignments with this answer."""
    cached = pool.answer_g_cache.get(ans)
    if cached is not None:
        return cached
    mask = answer_masks[ans]
    vec, total = _pool_g(pool, mask)
    pool.answer_g_cache[ans] = (vec, total)
    return vec, total


def _reachable(pool, state_mask, row_idx):
    key = (state_mask, row_idx)
    cached = pool.reach_cache.get(key)
    if cached is not None:
        return cached
    ans_map = pool.answer_masks[row_idx]
    out = []
    for ans, amask in ans_map.items():
        child = state_mask & amask
        if child:
            out.append((ans, child))
    out.sort(key=lambda item: item[0])
    pool.reach_cache[key] = out
    return out


def settle(case):
    cutoff = date.fromisoformat(case["cutoff"])
    holidays = {date.fromisoformat(x) for x in case.get("holidays", [])}
    opening = case["opening"]

    # ------------------------------------------------------------------
    # Batches, events, net positions and closing reserves.
    # ------------------------------------------------------------------
    included_batches = {}
    batch_order = []
    for b in case.get("batches", []):
        bd = date.fromisoformat(b["date"])
        if bd <= cutoff:
            bid = b["id"]
            if bid not in included_batches:
                included_batches[bid] = {
                    "id": bid,
                    "pool": b["pool"],
                    "merchant": b["merchant"],
                    "date": bd,
                }
                batch_order.append(bid)

    net_by_batch = {bid: 0 for bid in batch_order}
    hold_sum = {}
    release_sum = {}
    seen_events = set()

    for ev in case.get("events", []):
        eid = ev["id"]
        if eid in seen_events:
            continue
        seen_events.add(eid)

        ed = date.fromisoformat(ev["date"])
        if ed > cutoff:
            continue
        bid = ev["batch"]
        if bid not in included_batches:
            continue

        b = included_batches[bid]
        cents = ev["cents"]
        kind = ev["kind"]
        if kind == "sale":
            net_by_batch[bid] += cents
        elif kind == "refund":
            net_by_batch[bid] -= cents
        elif kind == "fee":
            net_by_batch[bid] -= cents
        elif kind == "hold":
            net_by_batch[bid] -= cents
            merchant = b["merchant"]
            hold_sum[merchant] = hold_sum.get(merchant, 0) + cents
        elif kind == "release":
            net_by_batch[bid] += cents
            merchant = b["merchant"]
            release_sum[merchant] = release_sum.get(merchant, 0) + cents

    net_out = {bid: net_by_batch[bid] for bid in sorted(batch_order)}

    all_merchants = set(opening)
    for b in included_batches.values():
        all_merchants.add(b["merchant"])
    all_merchants = sorted(all_merchants)

    closing = {}
    for m in all_merchants:
        closing[m] = (
            opening.get(m, 0)
            + hold_sum.get(m, 0)
            - release_sum.get(m, 0)
        )

    # ------------------------------------------------------------------
    # Included bank rows, grouped by pool.
    # ------------------------------------------------------------------
    batches_by_pool = {}
    for bid in batch_order:
        b = included_batches[bid]
        batches_by_pool.setdefault(b["pool"], []).append(bid)

    rows_by_pool = {}
    for row in case.get("bank", []):
        rd = date.fromisoformat(row["date"])
        if rd <= cutoff:
            rows_by_pool.setdefault(row["pool"], []).append(row)

    pool_names = sorted(set(batches_by_pool) | set(rows_by_pool))

    window_end_cache = {}

    def second_following_business_day(bd):
        end = window_end_cache.get(bd)
        if end is not None:
            return end
        d = bd
        count = 0
        while count < 2:
            d += timedelta(days=1)
            if d.weekday() < 5 and d not in holidays:
                count += 1
        window_end_cache[bd] = d
        return d

    pools = []

    for pname in pool_names:
        batch_ids = sorted(batches_by_pool.get(pname, []))
        rows = sorted(rows_by_pool.get(pname, []), key=lambda r: r["id"])
        batch_bit = {bid: (1 << i) for i, bid in enumerate(batch_ids)}

        merchants = sorted({
            included_batches[bid]["merchant"] for bid in batch_ids
        })
        merchant_index = {m: i for i, m in enumerate(merchants)}
        m_count = len(merchants)

        # Precompute the eligible batch list for each row and all valid
        # one- or two-batch explanations for that row.
        row_explanations = []
        for row in rows:
            dep_date = date.fromisoformat(row["date"])
            cents = row["cents"]
            listed = set(row.get("eligible", []))
            eligible = []
            for bid in batch_ids:
                b = included_batches[bid]
                bd = b["date"]
                if bid in listed and bd <= dep_date <= second_following_business_day(bd):
                    eligible.append(bid)

            memo = row.get("memo")
            explanations = []
            if memo is not None:
                if isinstance(memo, str):
                    memo_ids = [memo]
                else:
                    try:
                        memo_ids = list(memo)
                    except TypeError:
                        memo_ids = None
                valid = memo_ids is not None and len(memo_ids) in (1, 2)
                if valid:
                    if len(set(memo_ids)) != len(memo_ids):
                        valid = False
                    else:
                        elig_set = set(eligible)
                        for bid in memo_ids:
                            if bid not in elig_set:
                                valid = False
                                break
                        if valid:
                            mset = {
                                included_batches[bid]["merchant"]
                                for bid in memo_ids
                            }
                            if len(mset) != 1:
                                valid = False
                            elif sum(net_by_batch[bid] for bid in memo_ids) != cents:
                                valid = False
                if valid:
                    ids = tuple(sorted(memo_ids))
                    mask = 0
                    for bid in ids:
                        mask |= batch_bit[bid]
                    merchant = included_batches[ids[0]]["merchant"]
                    explanations.append(
                        _Expl(ids, mask, merchant_index[merchant])
                    )
            else:
                # Single-batch explanations.
                for bid in eligible:
                    if net_by_batch[bid] == cents:
                        merchant = included_batches[bid]["merchant"]
                        explanations.append(
                            _Expl(
                                (bid,),
                                batch_bit[bid],
                                merchant_index[merchant],
                            )
                        )
                # Two-batch explanations.
                le = len(eligible)
                for i in range(le):
                    bi = eligible[i]
                    mi = included_batches[bi]["merchant"]
                    ni = net_by_batch[bi]
                    for j in range(i + 1, le):
                        bj = eligible[j]
                        if included_batches[bj]["merchant"] != mi:
                            continue
                        if ni + net_by_batch[bj] == cents:
                            ids = tuple(sorted((bi, bj)))
                            explanations.append(
                                _Expl(
                                    ids,
                                    batch_bit[bi] | batch_bit[bj],
                                    merchant_index[mi],
                                )
                            )
                explanations.sort(key=lambda e: e.answer)
            row_explanations.append(explanations)

        # Enumerate all feasible local assignments.
        r_count = len(rows)
        if r_count == 0:
            assignments = [()]
            answers_list = [()]
            credits_list = [tuple([0] * m_count)]
        else:
            chosen = [None] * r_count
            assignments = []
            answers_list = []
            credits_list = []
            all_rows_mask = (1 << r_count) - 1

            def search(used_mask, unassigned_mask):
                if unassigned_mask == 0:
                    ans_tuple = tuple(chosen[r].answer for r in range(r_count))
                    cred = [0] * m_count
                    for r in range(r_count):
                        cred[chosen[r].merchant] += rows[r]["cents"]
                    assignments.append(ans_tuple)
                    answers_list.append(ans_tuple)
                    credits_list.append(tuple(cred))
                    return

                best_r = -1
                best_opts = None
                tmp = unassigned_mask
                while tmp:
                    lsb = tmp & -tmp
                    r = lsb.bit_length() - 1
                    tmp ^= lsb
                    opts = [
                        e for e in row_explanations[r]
                        if (e.mask & used_mask) == 0
                    ]
                    if not opts:
                        return
                    if best_opts is None or len(opts) < len(best_opts):
                        best_r = r
                        best_opts = opts

                new_unassigned = unassigned_mask & ~(1 << best_r)
                for e in best_opts:
                    chosen[best_r] = e
                    search(used_mask | e.mask, new_unassigned)
                chosen[best_r] = None

            search(0, all_rows_mask)

        answer_masks = []
        for r in range(r_count):
            amap = {}
            for idx, ans_tuple in enumerate(answers_list):
                ans = ans_tuple[r]
                amap[ans] = amap.get(ans, 0) | (1 << idx)
            answer_masks.append(amap)

        pool = _Pool(
            pname,
            batch_ids,
            rows,
            merchants,
            merchant_index,
            assignments,
            answers_list,
            credits_list,
            answer_masks,
        )
        ans_batch = []
        for r in range(r_count):
            d = {}
            for e in row_explanations[r]:
                d[e.answer] = e.mask
            ans_batch.append(d)
        pool.ans_batch = ans_batch
        pools.append(pool)

    # ------------------------------------------------------------------
    # Optimal adaptive plan with at most two receipts globally.
    # ------------------------------------------------------------------
    num_pools = len(pools)
    full_masks = [pool.full_mask for pool in pools]
    full_g = []
    base_full_sum = 0
    for pool in pools:
        _, total = _pool_g(pool, pool.full_mask)
        full_g.append(total)
        base_full_sum += total

    # Precompute, for each pool, the best single-row query from its full
    # state.  Results for individual answers are cached by answer key (which
    # is independent of how the state was reached).
    best_single = []
    for q, pool_q in enumerate(pools):
        full_q = pool_q.full_mask
        base_q = full_g[q]
        best_row = None
        best_parts = None
        best_worst = base_q
        for rq in range(len(pool_q.rows)):
            amap = pool_q.answer_masks[rq]
            if len(amap) <= 1:
                continue
            q_worst = min(
                _answer_g(pool_q, amap, ans)[1] for ans in amap
            )
            if q_worst > best_worst:
                best_worst = q_worst
                best_row = rq
                best_parts = None
        best_single.append((best_worst, best_row))

    def parts_for(pool, mask, row_idx):
        key = (mask, row_idx)
        cached = pool.reach_cache.get(key)
        if cached is not None:
            return cached
        amap = pool.answer_masks[row_idx]
        out = []
        for ans in amap:
            child = mask & amap[ans]
            if child:
                out.append((ans, child))
        out.sort(key=lambda item: item[0])
        pool.reach_cache[key] = out
        return out

    # Choose the first receipt (or stop immediately).  After the first
    # answer we consider stopping, asking again in the same pool, or asking
    # in one other still-untouched pool (which then uses its single best
    # query).  A query whose answer is forced by the current state is
    # skipped since it can convey no information.
    best_root_val = base_full_sum
    best_root_action = ("stop",)

    for pi, pool in enumerate(pools):
        full = pool.full_mask
        other_base = base_full_sum - full_g[pi]
        for r in range(len(pool.rows)):
            amap = pool.answer_masks[r]
            if len(amap) <= 1:
                continue
            # Best second query into another untouched pool, independent of
            # the branch in pi.
            best_q_info = None
            best_q_val = -1
            for q in range(num_pools):
                if q == pi:
                    continue
                q_worst, q_row = best_single[q]
                if q_row is None:
                    continue
                if q_worst > best_q_val:
                    best_q_val = q_worst
                    best_q_info = (q, q_row)
            branch_info = []
            worst = None
            for ans in amap:
                child = amap[ans]
                child_g = _answer_g(pool, amap, ans)[1]
                # Option: stop after this first answer.
                best_val = other_base + child_g
                best_action = ("stop",)
                # Option: use the second receipt in the same pool.  The
                # child state is exactly the answer's assignment set, so its
                # continuations can be evaluated by answer masks directly.
                for r2 in range(len(pool.rows)):
                    if r2 == r:
                        continue
                    amap2 = pool.answer_masks[r2]
                    if len(amap2) <= 1:
                        continue
                    # Group by answer so identical child states (e.g. when
                    # both answer cells collapse to the same assignment set)
                    # count only once.
                    child_vals = {}
                    for ans2 in amap2:
                        cell = child & amap2[ans2]
                        if cell:
                            child_vals[cell] = _pool_g(pool, cell)[1]
                    if len(child_vals) <= 1:
                        continue
                    val = other_base + min(child_vals.values())
                    if val > best_val:
                        best_val = val
                        best_action = ("same", r2)
                # Option: use the second receipt in another untouched pool.
                if best_q_info is not None:
                    q, q_row = best_q_info
                    val = (
                        base_full_sum - full_g[pi] - full_g[q]
                        + child_g + best_q_val
                    )
                    if val > best_val:
                        best_val = val
                        best_action = ("other", q, q_row)
                branch_info.append((ans, child, best_val, best_action))
                if worst is None or best_val < worst:
                    worst = best_val
            if worst > best_root_val:
                best_root_val = worst
                best_root_action = ("ask", pi, r, branch_info)

    def make_pay(state_masks):
        pay = {m: 0 for m in all_merchants}
        for pi, pool in enumerate(pools):
            vec, _ = _pool_g(pool, state_masks[pi])
            for j, m in enumerate(pool.merchants):
                pay[m] = pay.get(m, 0) + vec[j]
        return pay

    def build_after_first(pi, mask_p, action):
        if action[0] == "stop":
            states = list(full_masks)
            states[pi] = mask_p
            return {"pay": make_pay(states)}

        if action[0] == "same":
            _, r2 = action
            pool = pools[pi]
            branches = []
            for ans2, child2 in parts_for(pool, mask_p, r2):
                states = list(full_masks)
                states[pi] = child2
                branches.append({
                    "batches": list(ans2),
                    "then": {"pay": make_pay(states)},
                })
            return {
                "ask": pool.rows[r2]["id"],
                "branches": branches,
            }

        if action[0] == "other":
            _, q, rq = action
            pool_q = pools[q]
            branches = []
            for ans, child_q in parts_for(pool_q, pool_q.full_mask, rq):
                states = list(full_masks)
                states[pi] = mask_p
                states[q] = child_q
                branches.append({
                    "batches": list(ans),
                    "then": {"pay": make_pay(states)},
                })
            return {
                "ask": pool_q.rows[rq]["id"],
                "branches": branches,
            }

    if best_root_action[0] == "stop":
        plan = {"pay": make_pay(list(full_masks))}
    else:
        _, pi, r, branch_info = best_root_action
        pool = pools[pi]
        branches = []
        for ans, child_mask, _, action in branch_info:
            then_node = build_after_first(pi, child_mask, action)
            branches.append({
                "batches": list(ans),
                "then": then_node,
            })
        plan = {
            "ask": pool.rows[r]["id"],
            "branches": branches,
        }

    return {
        "net": net_out,
        "closing": closing,
        "plan": plan,
    }
