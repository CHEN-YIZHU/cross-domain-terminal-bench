"""Settlement desk workpaper: reconstruction, feasible assignments and adaptive plan."""

from datetime import date, timedelta
from itertools import combinations


class _Pool:
    __slots__ = (
        "pool_id",
        "row_ids",
        "merchants",
        "assignments",
        "contribs",
        "answer_masks",
        "initial_mask",
        "mins_cache",
        "score_cache",
        "gain_cache",
        "best_cache",
    )

    def __init__(self, pool_id, row_ids, merchants, assignments, contribs, answer_masks):
        self.pool_id = pool_id
        self.row_ids = row_ids
        self.merchants = merchants
        self.assignments = assignments
        self.contribs = contribs
        self.answer_masks = answer_masks
        self.initial_mask = (1 << len(assignments)) - 1
        self.mins_cache = {}
        self.score_cache = {}
        self.gain_cache = {}
        self.best_cache = {}


def _memo_tuple(memo):
    if memo is None:
        return None
    if isinstance(memo, (list, tuple)):
        return tuple(sorted(memo))
    return (memo,)


def settle(case):
    cutoff = date.fromisoformat(case["cutoff"])
    holidays = {date.fromisoformat(s) for s in case.get("holidays", [])}
    opening = dict(case["opening"])
    all_merchants = list(opening.keys())

    # Included batches (contractual date through cutoff).
    included = {}
    for b in case.get("batches", []):
        bd = date.fromisoformat(b["date"])
        if bd <= cutoff:
            included[b["id"]] = {
                "id": b["id"],
                "pool": b["pool"],
                "merchant": b["merchant"],
                "date": bd,
            }

    net = {bid: 0 for bid in included}
    closing = dict(opening)

    # Deduplicate events by ID, then apply cutoff and included-batch filters.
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
        b = included.get(bid)
        if b is None:
            continue
        kind = ev["kind"]
        cents = ev["cents"]
        if kind == "sale":
            net[bid] += cents
        elif kind == "refund" or kind == "fee":
            net[bid] -= cents
        elif kind == "hold":
            net[bid] -= cents
            m = b["merchant"]
            closing[m] = closing.get(m, 0) + cents
        elif kind == "release":
            net[bid] += cents
            m = b["merchant"]
            closing[m] = closing.get(m, 0) - cents

    # Cache for the second following business day of a date.
    second_bd_cache = {}

    def second_following_business_day(d):
        val = second_bd_cache.get(d)
        if val is not None:
            return val
        cur = d
        count = 0
        while count < 2:
            cur += timedelta(days=1)
            if cur.weekday() < 5 and cur not in holidays:
                count += 1
        second_bd_cache[d] = cur
        return cur

    # Group included batches and included bank rows by pool.
    pool_batches = {}
    for bid, b in included.items():
        pool_batches.setdefault(b["pool"], []).append(bid)

    pool_bank_rows = {}
    for row in case.get("bank", []):
        rd = date.fromisoformat(row["date"])
        if rd > cutoff:
            continue
        eligible_list = row.get("eligible")
        if eligible_list is None:
            eligible_list = []
        row_data = {
            "id": row["id"],
            "pool": row["pool"],
            "cents": row["cents"],
            "eligible": eligible_list,
            "memo": row.get("memo"),
        }
        pool_bank_rows.setdefault(row["pool"], []).append((row_data, rd))

    pool_infos = []
    for pid in sorted(pool_batches.keys()):
        bids = sorted(pool_batches[pid])
        batch_merchant = {bid: included[bid]["merchant"] for bid in bids}
        batch_date = {bid: included[bid]["date"] for bid in bids}
        batch_bit = {bid: (1 << i) for i, bid in enumerate(bids)}

        row_infos = []
        for row, rd in pool_bank_rows.get(pid, []):
            eligible_set = set(row.get("eligible") or [])
            memo_ids = _memo_tuple(row.get("memo"))
            cents = row["cents"]

            elig_batches = []
            for bid in bids:
                if bid not in eligible_set:
                    continue
                bdate = batch_date[bid]
                if rd < bdate:
                    continue
                if rd > second_following_business_day(bdate):
                    continue
                elig_batches.append(bid)

            by_merchant = {}
            for bid in elig_batches:
                by_merchant.setdefault(batch_merchant[bid], []).append(bid)

            candidates = []
            # One-batch explanations.
            for bid in elig_batches:
                if net[bid] != cents:
                    continue
                choice = (bid,)
                if memo_ids is None or choice == memo_ids:
                    candidates.append(choice)
            # Two-batch explanations (same merchant).
            for mbatches in by_merchant.values():
                for b1, b2 in combinations(mbatches, 2):
                    if net[b1] + net[b2] != cents:
                        continue
                    choice = (b1, b2)
                    if memo_ids is None or choice == memo_ids:
                        candidates.append(choice)

            row_infos.append({
                "id": row["id"],
                "cents": cents,
                "candidates": candidates,
            })

        # Enumerate all feasible local assignments by backtracking over rows.
        nrows = len(row_infos)
        cand_info = []
        for info in row_infos:
            c_list = []
            for ch in info["candidates"]:
                mask = 0
                for bid in ch:
                    mask |= batch_bit[bid]
                c_list.append((ch, mask))
            cand_info.append(c_list)

        raw_assignments = []

        def backtrack_mru(pos, used, chosen, unrolled):
            if pos == nrows:
                full = [None] * nrows
                for ri, ch in zip(unrolled, chosen):
                    full[ri] = ch
                raw_assignments.append(tuple(full))
                return
            ri = mru_order[pos]
            for ch, mask in cand_info[ri]:
                if used & mask:
                    continue
                chosen.append(ch)
                backtrack_mru(pos + 1, used | mask, chosen, unrolled)
                chosen.pop()

        if nrows <= 8:
            # Static MRU ordering (the contract caps rows per pool at 5).
            mru_order = sorted(
                range(nrows),
                key=lambda i: (len(cand_info[i]), row_infos[i]["id"]),
            )
            backtrack_mru(0, 0, [], mru_order)
        else:
            # Defensive general fallback for larger-than-expected pools.
            remaining = list(range(nrows))
            chosen_order = []

            def backtrack_dyn(pos, used, chosen):
                if pos == nrows:
                    full = [None] * nrows
                    for ri, ch in zip(chosen_order, chosen):
                        full[ri] = ch
                    raw_assignments.append(tuple(full))
                    return
                best_i = None
                best_key = None
                best_opts = None
                for ri in remaining:
                    opts = [
                        (ch, mask)
                        for ch, mask in cand_info[ri]
                        if not (used & mask)
                    ]
                    key = (len(opts), len(cand_info[ri]), row_infos[ri]["id"])
                    if best_key is None or key < best_key:
                        best_key = key
                        best_i = ri
                        best_opts = opts
                if not best_opts:
                    return
                chosen_order.append(best_i)
                remaining.remove(best_i)
                for ch, mask in best_opts:
                    chosen.append(ch)
                    backtrack_dyn(pos + 1, used | mask, chosen)
                    chosen.pop()
                remaining.append(best_i)
                chosen_order.pop()

            backtrack_dyn(0, 0, [])

        merchants = sorted({batch_merchant[bid] for bid in bids})
        midx = {m: i for i, m in enumerate(merchants)}
        contribs = []
        for choice_tuple in raw_assignments:
            arr = [0] * len(merchants)
            for ri, ch in enumerate(choice_tuple):
                if not ch:
                    continue
                m = batch_merchant[ch[0]]
                arr[midx[m]] += row_infos[ri]["cents"]
            contribs.append(tuple(arr))

        row_ids = [ri["id"] for ri in row_infos]
        answer_masks = []
        for ri in range(len(row_infos)):
            amap = {}
            for ai, choice_tuple in enumerate(raw_assignments):
                ans = choice_tuple[ri]
                amap[ans] = amap.get(ans, 0) | (1 << ai)
            answer_masks.append(sorted(amap.items(), key=lambda kv: kv[0]))

        pool_infos.append(_Pool(
            pid,
            row_ids,
            merchants,
            raw_assignments,
            contribs,
            answer_masks,
        ))

    pools = pool_infos

    def local_mins(pi, mask):
        pool = pools[pi]
        cached = pool.mins_cache.get(mask)
        if cached is not None:
            return cached
        mcount = len(pool.merchants)
        if mask == 0:
            vals = tuple([0] * mcount)
        else:
            mins = None
            x = mask
            while x:
                lsb = x & -x
                ai = lsb.bit_length() - 1
                x ^= lsb
                c = pool.contribs[ai]
                if mins is None:
                    mins = list(c)
                else:
                    for j in range(mcount):
                        if c[j] < mins[j]:
                            mins[j] = c[j]
            vals = tuple(0 if v is None else v for v in mins)
        pool.mins_cache[mask] = vals
        return vals

    def pool_score(pi, mask):
        pool = pools[pi]
        cached = pool.score_cache.get(mask)
        if cached is not None:
            return cached
        val = sum(local_mins(pi, mask))
        pool.score_cache[mask] = val
        return val

    def reachable_answers(pi, mask, ri):
        return [
            (ans, am)
            for ans, am in pools[pi].answer_masks[ri]
            if am & mask
        ]

    def gain(pi, mask, ri):
        pool = pools[pi]
        key = (mask, ri)
        cached = pool.gain_cache.get(key)
        if cached is not None:
            return cached
        possible = reachable_answers(pi, mask, ri)
        if len(possible) <= 1:
            val = 0
        else:
            base = pool_score(pi, mask)
            worst = None
            for ans, am in possible:
                sc = pool_score(pi, mask & am)
                if worst is None or sc < worst:
                    worst = sc
            val = worst - base
            if val < 0:
                val = 0
        pool.gain_cache[key] = val
        return val

    def best_gain_with_arg(pi, mask):
        pool = pools[pi]
        cached = pool.best_cache.get((mask, -1))
        if cached is not None:
            return cached
        best_g = 0
        best_r = None
        for ri in range(len(pool.row_ids)):
            g = gain(pi, mask, ri)
            if g > best_g:
                best_g = g
                best_r = ri
        pool.best_cache[(mask, -1)] = (best_g, best_r)
        return best_g, best_r

    def best_gain_excluding_with_arg(pi, mask, excl_ri):
        pool = pools[pi]
        key = (mask, excl_ri)
        cached = pool.best_cache.get(key)
        if cached is not None:
            return cached
        best_g = 0
        best_r = None
        for ri in range(len(pool.row_ids)):
            if ri == excl_ri:
                continue
            g = gain(pi, mask, ri)
            if g > best_g:
                best_g = g
                best_r = ri
        pool.best_cache[key] = (best_g, best_r)
        return best_g, best_r

    def state_pay(state):
        pay = {m: 0 for m in all_merchants}
        for pi, mask in enumerate(state):
            pool = pools[pi]
            mins = local_mins(pi, mask)
            for j, m in enumerate(pool.merchants):
                pay[m] = pay.get(m, 0) + mins[j]
        return pay

    initial_state = tuple(pool.initial_mask for pool in pools)
    base_scores = [pool_score(pi, pool.initial_mask) for pi, pool in enumerate(pools)]
    baseS = sum(base_scores)

    # Best second-question gain for each pool at its initial mask.
    init_best = [
        best_gain_with_arg(pi, pools[pi].initial_mask)
        for pi in range(len(pools))
    ]

    # Choose the first question, maximizing worst-case total after two questions.
    best_val = baseS
    best_action = None  # (pi, ri)

    for pi, pool in enumerate(pools):
        p_mask = pool.initial_mask
        p_score = base_scores[pi]
        other_gain = 0
        for q in range(len(pools)):
            if q != pi and init_best[q][0] > other_gain:
                other_gain = init_best[q][0]
        for ri in range(len(pool.row_ids)):
            possible = reachable_answers(pi, p_mask, ri)
            if len(possible) <= 1:
                continue
            worst = None
            for ans, am in possible:
                m2 = p_mask & am
                sc2 = pool_score(pi, m2)
                g2 = best_gain_excluding_with_arg(pi, m2, ri)[0]
                if other_gain > g2:
                    g2 = other_gain
                v = sc2 + g2
                if worst is None or v < worst:
                    worst = v
            cand = baseS - p_score + worst
            if cand > best_val:
                best_val = cand
                best_action = (pi, ri)

    def make_ask_node(pi, ri, state):
        pool = pools[pi]
        mask = state[pi]
        possible = reachable_answers(pi, mask, ri)
        branches = []
        for ans, am in possible:
            ns_list = list(state)
            ns_list[pi] = mask & am
            ns = tuple(ns_list)
            branches.append({
                "batches": list(ans),
                "then": {"pay": state_pay(ns)},
            })
        return {"ask": pool.row_ids[ri], "branches": branches}

    if best_action is None:
        plan = {"pay": state_pay(initial_state)}
    else:
        pi, ri = best_action
        pool = pools[pi]
        p_mask = pool.initial_mask
        p_score = base_scores[pi]
        other_gain = 0
        for q in range(len(pools)):
            if q != pi and init_best[q][0] > other_gain:
                other_gain = init_best[q][0]
        forbidden_row_id = pool.row_ids[ri]

        root_branches = []
        for ans, am in reachable_answers(pi, p_mask, ri):
            m2 = p_mask & am
            ns_list = list(initial_state)
            ns_list[pi] = m2
            ns = tuple(ns_list)
            s_child = baseS - p_score + pool_score(pi, m2)
            g_same = best_gain_excluding_with_arg(pi, m2, ri)[0]
            g_avail = other_gain if other_gain > g_same else g_same

            if g_avail <= 0:
                child_node = {"pay": state_pay(ns)}
            else:
                # Pick a second question attaining g_avail, excluding the first row.
                chosen_q = None
                chosen_r = None
                if other_gain >= g_same and other_gain > 0:
                    for q in range(len(pools)):
                        if q == pi:
                            continue
                        if init_best[q][0] == other_gain and init_best[q][1] is not None:
                            chosen_q = q
                            chosen_r = init_best[q][1]
                            break
                if chosen_q is None:
                    # Must be a different row in the same pool.
                    bg, br = best_gain_excluding_with_arg(pi, m2, ri)
                    if bg > 0 and br is not None:
                        chosen_q = pi
                        chosen_r = br
                if chosen_q is None:
                    # Fallback (should not occur): stop at child.
                    child_node = {"pay": state_pay(ns)}
                else:
                    child_node = make_ask_node(chosen_q, chosen_r, ns)

            root_branches.append({
                "batches": list(ans),
                "then": child_node,
            })

        plan = {"ask": forbidden_row_id, "branches": root_branches}

    return {
        "net": net,
        "closing": closing,
        "plan": plan,
    }
