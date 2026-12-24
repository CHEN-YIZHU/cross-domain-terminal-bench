from datetime import date, timedelta
from collections import defaultdict


def settle(case):
    cutoff = date.fromisoformat(case["cutoff"])
    holidays = {date.fromisoformat(x) for x in case.get("holidays", [])}
    opening = dict(case["opening"])

    def is_business_day(d):
        return d.weekday() < 5 and d not in holidays

    sbd_cache = {}

    def second_business_day(d):
        res = sbd_cache.get(d)
        if res is not None:
            return res
        count = 0
        cur = d
        while count < 2:
            cur += timedelta(days=1)
            if is_business_day(cur):
                count += 1
        sbd_cache[d] = cur
        return cur

    # ---- Batches -------------------------------------------------------
    included_batches = {}
    batch_pool = {}
    batch_merchant = {}
    batch_date = {}
    batch_net = defaultdict(int)

    for b in case.get("batches", []):
        bd = date.fromisoformat(b["date"])
        if bd <= cutoff:
            bid = b["id"]
            included_batches[bid] = b
            batch_pool[bid] = b["pool"]
            batch_merchant[bid] = b["merchant"]
            batch_date[bid] = bd

    # ---- Events --------------------------------------------------------
    seen_events = set()
    holds = defaultdict(int)
    releases = defaultdict(int)

    for e in case.get("events", []):
        eid = e["id"]
        if eid in seen_events:
            continue
        seen_events.add(eid)
        ed = date.fromisoformat(e["date"])
        if ed > cutoff:
            continue
        bid = e["batch"]
        if bid not in included_batches:
            continue
        kind = e["kind"]
        amt = e["cents"]
        if kind == "sale":
            batch_net[bid] += amt
        elif kind == "refund":
            batch_net[bid] -= amt
        elif kind == "fee":
            batch_net[bid] -= amt
        elif kind == "hold":
            batch_net[bid] -= amt
            holds[bid] += amt
        elif kind == "release":
            batch_net[bid] += amt
            releases[bid] += amt

    net = {bid: int(batch_net.get(bid, 0)) for bid in included_batches}

    # ---- Closing reserves ---------------------------------------------
    closing = {m: int(v) for m, v in opening.items()}
    for bid in included_batches:
        m = batch_merchant[bid]
        if m not in closing:
            closing[m] = 0
    for bid in included_batches:
        m = batch_merchant[bid]
        closing[m] += int(holds.get(bid, 0)) - int(releases.get(bid, 0))

    # ---- Included bank rows -------------------------------------------
    bank_rows = []
    for r in case.get("bank", []):
        rd = date.fromisoformat(r["date"])
        if rd <= cutoff:
            bank_rows.append(r)

    pools_batches = defaultdict(list)
    for bid in included_batches:
        pools_batches[batch_pool[bid]].append(bid)
    pools_rows = defaultdict(list)
    for r in bank_rows:
        pools_rows[r["pool"]].append(r)

    pool_names = sorted(set(pools_batches) | set(pools_rows))
    pool_index = {p: i for i, p in enumerate(pool_names)}

    # ---- Build each pool's feasible local assignments ------------------
    pool_data = {}
    for p in pool_names:
        bids = sorted(pools_batches.get(p, []))
        rows = sorted(pools_rows.get(p, []), key=lambda r: r["id"])
        row_date = {r["id"]: date.fromisoformat(r["date"]) for r in rows}
        row_cents = {r["id"]: int(r["cents"]) for r in rows}

        candidates_by_row = {}
        for r in rows:
            rid = r["id"]
            cents = row_cents[rid]
            rd = row_date[rid]
            elig = set(r.get("eligible") or [])
            memo = r.get("memo")
            cands = set()

            if memo is not None:
                try:
                    raw = list(memo)
                except TypeError:
                    raw = None
                if raw is not None and all(isinstance(x, str) for x in raw) and len(raw) in (1, 2) and len(set(raw)) == len(raw):
                    ok = True
                    merchs = set()
                    total = 0
                    for bid in raw:
                        if bid not in included_batches:
                            ok = False
                            break
                        if batch_pool.get(bid) != p or bid not in elig:
                            ok = False
                            break
                        bd = batch_date[bid]
                        if rd < bd or rd > second_business_day(bd):
                            ok = False
                            break
                        merchs.add(batch_merchant[bid])
                        total += batch_net.get(bid, 0)
                    if ok and len(merchs) == 1 and total == cents:
                        cands.add(tuple(sorted(raw)))
            else:
                elig_batches = []
                for bid in bids:
                    if bid not in elig:
                        continue
                    bd = batch_date[bid]
                    if bd <= rd <= second_business_day(bd):
                        elig_batches.append(bid)
                # one-batch explanations
                for bid in elig_batches:
                    if batch_net.get(bid, 0) == cents:
                        cands.add((bid,))
                # two-batch explanations
                L = len(elig_batches)
                for i in range(L):
                    b1 = elig_batches[i]
                    m1 = batch_merchant[b1]
                    n1 = batch_net.get(b1, 0)
                    for j in range(i + 1, L):
                        b2 = elig_batches[j]
                        if batch_merchant[b2] != m1:
                            continue
                        if n1 + batch_net.get(b2, 0) == cents:
                            cands.add(tuple(sorted((b1, b2))))

            candidates_by_row[rid] = sorted(cands)

        # Enumerate all ways to choose one candidate per row, disjoint.
        if not rows:
            assignments = [{}]
        elif any(not candidates_by_row[r["id"]] for r in rows):
            assignments = []
        else:
            rows_sorted = sorted(rows, key=lambda r: (len(candidates_by_row[r["id"]]), r["id"]))
            batch_bit = {bid: 1 << i for i, bid in enumerate(bids)}
            cand_info = []
            for r in rows_sorted:
                rid = r["id"]
                lst = []
                for cand in candidates_by_row[rid]:
                    cmask = 0
                    for bid in cand:
                        cmask |= batch_bit[bid]
                    lst.append((cand, cmask))
                cand_info.append((rid, lst))

            assignments = []
            cur = {}
            nrows_c = len(cand_info)

            def dfs(used):
                if len(cur) == nrows_c:
                    assignments.append(dict(cur))
                    return
                # Choose the unassigned row with the fewest currently viable
                # candidates (minimum-remaining-values), with forward check.
                best_choice = None
                best_viable = None
                for rid, lst in cand_info:
                    if rid in cur:
                        continue
                    viable = [(cand, cm) for cand, cm in lst if (used & cm) == 0]
                    if not viable:
                        return
                    if best_viable is None or len(viable) < len(best_viable):
                        best_choice = (rid, viable)
                        best_viable = viable
                        if len(viable) == 1:
                            break
                rid, viable = best_choice
                for cand, cmask in viable:
                    cur[rid] = cand
                    dfs(used | cmask)
                    del cur[rid]

            dfs(0)

        local_merchants = sorted({batch_merchant[bid] for bid in bids})
        m_index = {m: i for i, m in enumerate(local_merchants)}
        credited_vectors = []
        for asg in assignments:
            vec = [0] * len(local_merchants)
            for rid, cand in asg.items():
                m = batch_merchant[cand[0]]
                vec[m_index[m]] += row_cents[rid]
            credited_vectors.append(tuple(vec))

        row_ids = [r["id"] for r in rows]
        n_asg = len(assignments)
        full_mask = (1 << n_asg) - 1 if n_asg else 0
        ans_masks = {}
        for rid in row_ids:
            groups = defaultdict(int)
            for idx, asg in enumerate(assignments):
                groups[asg[rid]] |= (1 << idx)
            ans_masks[rid] = dict(groups)

        # Compress assignment bits to the classes that have identical credited
        # amounts and identical answers on every bank row.  Only these classes
        # can affect a future answer or a final payment.
        class_id = {}
        class_masks = []
        for idx in range(n_asg):
            sig = [tuple(credited_vectors[idx])]
            for rid in row_ids:
                sig.append((rid, assignments[idx][rid]))
            key = tuple(sig)
            cid = class_id.get(key)
            if cid is None:
                cid = len(class_masks)
                class_id[key] = cid
                class_masks.append(0)
            class_masks[cid] |= (1 << idx)
        n_classes = len(class_masks)
        compressed_full = (1 << n_classes) - 1 if n_classes else 0
        class_credit = [None] * n_classes
        for cid, cmask in enumerate(class_masks):
            idx = cmask.bit_length() - 1
            class_credit[cid] = credited_vectors[idx]
        class_answers = {}
        for rid in row_ids:
            d = {}
            for ans, amask in ans_masks[rid].items():
                cm = 0
                for cid, class_mask in enumerate(class_masks):
                    if amask & class_mask:
                        cm |= 1 << cid
                if cm:
                    d[ans] = cm
            class_answers[rid] = d

        pool_data[p] = {
            "rows": row_ids,
            "row_cents": row_cents,
            "credited": class_credit,
            "merchants": local_merchants,
            "ans_masks": class_answers,
            "full_mask": compressed_full,
            "v_cache": {},
        }

    def get_v_mask(p, mask):
        data = pool_data[p]
        cache = data["v_cache"]
        cached = cache.get(mask)
        if cached is not None:
            return cached
        m = len(data["merchants"])
        mins = [10**100] * m
        creds = data["credited"]
        mm = mask
        while mm:
            lsb = mm & -mm
            idx = lsb.bit_length() - 1
            vec = creds[idx]
            for i in range(m):
                val = vec[i]
                if val < mins[i]:
                    mins[i] = val
            mm ^= lsb
        res = (tuple(mins), sum(mins))
        cache[mask] = res
        return res

    def answer_branches(p, cur_mask, rid):
        data = pool_data[p]
        res = []
        if cur_mask == 0:
            return res
        for ans, amask in data["ans_masks"][rid].items():
            T = cur_mask & amask
            if T:
                res.append((ans, T))
        return res

    initial_state = tuple(pool_data[p]["full_mask"] for p in pool_names)

    # Initial values and best single-query value for each pool.
    v0 = {}
    best_row = {}
    d1 = {}
    for p in pool_names:
        data = pool_data[p]
        im = initial_state[pool_index[p]]
        v_init = get_v_mask(p, im)
        v0[p] = v_init
        bval = v_init[1]
        brow = None
        for rid in data["rows"]:
            worst = None
            for ans, T in answer_branches(p, im, rid):
                val = get_v_mask(p, T)[1]
                if worst is None or val < worst:
                    worst = val
            if worst is not None and worst > bval:
                bval = worst
                brow = rid
        best_row[p] = brow
        d1[p] = bval - v_init[1]

    V0 = sum(v0[p][1] for p in pool_names)

    # ---- Choose the optimal root action --------------------------------
    best_root_val = V0
    best_root_action = None

    for p in pool_names:
        data = pool_data[p]
        im = initial_state[pool_index[p]]
        base_other = V0 - v0[p][1]
        D_other = 0
        for q in pool_names:
            if q != p and d1[q] > D_other:
                D_other = d1[q]
        for rid in data["rows"]:
            worst_cont = None
            for ans, T in answer_branches(p, im, rid):
                vT = get_v_mask(p, T)[1]
                same_best = vT
                for s in data["rows"]:
                    if s == rid:
                        continue
                    worst_s = None
                    for ans2, T2 in answer_branches(p, T, s):
                        val = get_v_mask(p, T2)[1]
                        if worst_s is None or val < worst_s:
                            worst_s = val
                    if worst_s is not None and worst_s > same_best:
                        same_best = worst_s
                cont = base_other + max(vT + D_other, same_best)
                if worst_cont is None or cont < worst_cont:
                    worst_cont = cont
            if (best_root_action is None or worst_cont > best_root_val) and worst_cont is not None:
                best_root_val = worst_cont
                best_root_action = (p, rid)

    # ---- Global merchant list and pay-node builder ---------------------
    all_merchants = set(opening.keys())
    for bid in included_batches:
        all_merchants.add(batch_merchant[bid])
    for p in pool_names:
        for m in pool_data[p]["merchants"]:
            all_merchants.add(m)
    all_merchants = sorted(all_merchants)
    merch_idx = {m: i for i, m in enumerate(all_merchants)}
    def make_pay(state):
        totals = [0] * len(all_merchants)
        for pi, p in enumerate(pool_names):
            mins, _ = get_v_mask(p, state[pi])
            merchants = pool_data[p]["merchants"]
            for j, m in enumerate(merchants):
                totals[merch_idx[m]] += mins[j]
        return {"pay": {m: int(totals[merch_idx[m]]) for m in all_merchants}}

    # ---- Build the optimal plan ---------------------------------------
    if best_root_action is None:
        plan = make_pay(initial_state)
    else:
        p, rid = best_root_action
        data = pool_data[p]
        pidx = pool_index[p]
        im = initial_state[pidx]
        branches = []

        for ans, T in answer_branches(p, im, rid):
            state = list(initial_state)
            state[pidx] = T
            vT = get_v_mask(p, T)[1]

            # Best second query in the same pool.
            best_same_val = vT
            best_same_row = None
            best_same_answers = None
            for s in data["rows"]:
                if s == rid:
                    continue
                worst_s = None
                ans_list = []
                for ans2, T2 in answer_branches(p, T, s):
                    val = get_v_mask(p, T2)[1]
                    ans_list.append((ans2, T2))
                    if worst_s is None or val < worst_s:
                        worst_s = val
                if worst_s is not None and worst_s > best_same_val:
                    best_same_val = worst_s
                    best_same_row = s
                    best_same_answers = ans_list

            # Best second query in another pool.
            best_q = None
            best_q_gain = 0
            for q in pool_names:
                if q != p and d1[q] > best_q_gain:
                    best_q_gain = d1[q]
                    best_q = q

            stop_local = vT
            same_local = best_same_val
            other_local = vT + best_q_gain
            best_local = max(stop_local, same_local, other_local)

            if best_local == stop_local:
                then_node = make_pay(state)
            elif best_local == same_local and best_same_row is not None:
                sub_branches = []
                for ans2, T2 in best_same_answers:
                    st2 = list(state)
                    st2[pidx] = T2
                    sub_branches.append({"batches": list(ans2), "then": make_pay(st2)})
                sub_branches.sort(key=lambda br: br["batches"])
                then_node = {"ask": best_same_row, "branches": sub_branches}
            else:
                q = best_q
                qidx = pool_index[q]
                r2 = best_row[q]
                qdata = pool_data[q]
                qim = initial_state[qidx]
                sub_branches = []
                for ans2, Q2 in answer_branches(q, qim, r2):
                    st2 = list(state)
                    st2[qidx] = Q2
                    sub_branches.append({"batches": list(ans2), "then": make_pay(st2)})
                sub_branches.sort(key=lambda br: br["batches"])
                then_node = {"ask": r2, "branches": sub_branches}

            branches.append({"batches": list(ans), "then": then_node})

        branches.sort(key=lambda br: br["batches"])
        plan = {"ask": rid, "branches": branches}

    return {"net": net, "closing": closing, "plan": plan}
