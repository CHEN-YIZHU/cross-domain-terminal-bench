"""Settlement workpaper and two-receipt contingency plan.

Public entry point: ``settle(case) -> {"net": ..., "closing": ..., "plan": ...}``

The workpaper rebuilds per-batch nets and per-merchant closing reserves from
the raw exports, enumerates the locally feasible deposit-to-batch assignments
of each pool, and then searches the adaptive two-question decision space for a
plan that maximises the worst-case sum of the per-merchant guaranteed credits.

Key ideas
---------
* Pools are independent for reconstruction and for the feasibility of an
  assignment, so each pool's hypotheses live in a local list of up to 96
  assignments.  The global hypothesis space is their Cartesian product, which
  is never materialised.
* A pool state after some questions is just a bitmask over its local
  assignments.  With pools independent, the per-merchant guaranteed credit
  decomposes additively across pools: for merchant ``m`` the minimum across the
  product equals the sum of the poolwise minima, so
      payoff(state) = sum_p sum_m min_{a in state_p} credit_p(a, m).
  Hence a pool state's contribution ``F_p(mask)`` is a standalone cached
  function, and a question in pool p only re-evaluates pool p.
* Because pools interact only through the two-question budget, a question in
  another pool is summarised by that pool's best one-question improvement from
  its full state.  Same-pool second questions are checked exhaustively per
  branch of the first answer, which is exactly the adaptive-optimal play.
"""

from datetime import date, timedelta
from itertools import combinations
from collections import defaultdict


def _is_business_day(d, holidays):
    return d.weekday() < 5 and d not in holidays


def _second_business_day_after(d, holidays):
    """Calendar date of the second business day strictly after ``d``."""
    cur = d
    count = 0
    one = timedelta(days=1)
    while count < 2:
        cur += one
        if _is_business_day(cur, holidays):
            count += 1
    return cur


def _make_mask_evaluators(credits_list):
    """Return cached ``get_F(mask)`` and ``get_contrib(mask)`` evaluators.

    ``credits_list[a]`` maps merchant -> total deposit cents credited to that
    merchant under local assignment ``a`` (sparse: only nonzero merchants).

    ``get_contrib(mask)`` maps each merchant that is credited by *every*
    assignment in ``mask`` to its minimum credit over ``mask``.  Merchants
    credited by only part of ``mask`` have minimum 0 and are omitted.
    ``get_F(mask)`` is the sum of those minima.
    """
    f_cache = {}
    contrib_cache = {}

    def common_and_mins(mask):
        mm = mask
        keep = None
        while mm:
            lsb = mm & -mm
            idx = lsb.bit_length() - 1
            mm ^= lsb
            cr = credits_list[idx]
            if keep is None:
                keep = dict(cr)
            elif len(keep) <= len(cr):
                drop = []
                for m, mv in keep.items():
                    v = cr.get(m)
                    if v is None:
                        drop.append(m)
                    elif v < mv:
                        keep[m] = v
                for m in drop:
                    del keep[m]
            else:
                nxt = {}
                for m, v in cr.items():
                    mv = keep.get(m)
                    if mv is not None:
                        nxt[m] = v if v < mv else mv
                keep = nxt
            if not keep:
                return {}
        return keep if keep is not None else {}

    def get_contrib(mask):
        val = contrib_cache.get(mask)
        if val is None:
            val = {} if mask == 0 else common_and_mins(mask)
            contrib_cache[mask] = val
        return val

    def get_F(mask):
        val = f_cache.get(mask)
        if val is None:
            val = 0 if mask == 0 else sum(common_and_mins(mask).values())
            f_cache[mask] = val
        return val

    return get_F, get_contrib


def settle(case):
    cutoff = date.fromisoformat(case["cutoff"])
    holidays = {date.fromisoformat(h) for h in case.get("holidays", [])}

    opening = dict(case.get("opening", {}))

    # ------------------------------------------------------------------
    # Included batches: distinct ids, contractual date through cutoff.
    # ------------------------------------------------------------------
    batches = {}
    for rec in case.get("batches", []):
        bid = rec["id"]
        if bid in batches:
            continue
        bd = date.fromisoformat(rec["date"])
        if bd <= cutoff:
            batches[bid] = {
                "id": bid,
                "pool": rec["pool"],
                "merchant": rec["merchant"],
                "date": bd,
            }

    # Merchant universe: opening maps all merchants.  Be defensive about a
    # batch merchant missing from opening.
    all_merchants = list(opening.keys())
    merchant_seen = set(all_merchants)
    for b in batches.values():
        m = b["merchant"]
        if m not in merchant_seen:
            merchant_seen.add(m)
            all_merchants.append(m)
            opening[m] = 0

    # ------------------------------------------------------------------
    # Events: dedupe by event id, ignore after cutoff / future batches.
    # ------------------------------------------------------------------
    nets = {bid: 0 for bid in batches}
    closing = {m: opening.get(m, 0) for m in all_merchants}

    seen_events = set()
    for ev in case.get("events", []):
        eid = ev["id"]
        if eid in seen_events:
            continue
        seen_events.add(eid)

        if date.fromisoformat(ev["date"]) > cutoff:
            continue
        bid = ev["batch"]
        if bid not in batches:
            continue

        kind = ev["kind"]
        cents = ev["cents"]
        merchant = batches[bid]["merchant"]
        if kind == "sale":
            nets[bid] += cents
        elif kind == "refund":
            nets[bid] -= cents
        elif kind == "fee":
            nets[bid] -= cents
        elif kind == "hold":
            nets[bid] -= cents
            closing[merchant] += cents
        elif kind == "release":
            nets[bid] += cents
            closing[merchant] -= cents

    # ------------------------------------------------------------------
    # Included bank deposits.
    # ------------------------------------------------------------------
    bank_rows = []
    seen_bank_ids = set()
    for rec in case.get("bank", []):
        rid = rec["id"]
        if rid in seen_bank_ids:
            continue
        seen_bank_ids.add(rid)
        rd = date.fromisoformat(rec["date"])
        if rd > cutoff:
            continue
        bank_rows.append({
            "id": rec["id"],
            "pool": rec["pool"],
            "date": rd,
            "cents": rec["cents"],
            "eligible": set(rec.get("eligible") or ()),
            "memo": rec.get("memo"),
        })

    # ------------------------------------------------------------------
    # Group into pools; precompute each batch's eligibility window end.
    # ------------------------------------------------------------------
    pool_batches = defaultdict(list)
    for b in batches.values():
        pool_batches[b["pool"]].append(b)
    pool_banks = defaultdict(list)
    for row in bank_rows:
        pool_banks[row["pool"]].append(row)

    pool_ids = sorted(set(pool_batches) | set(pool_banks))

    window_end = {
        bid: _second_business_day_after(b["date"], holidays)
        for bid, b in batches.items()
    }

    # ------------------------------------------------------------------
    # Local feasible assignments per pool.
    # ------------------------------------------------------------------
    pools = []

    for pid in pool_ids:
        p_batches = pool_batches.get(pid, [])
        p_rows = pool_banks.get(pid, [])
        R = len(p_rows)

        row_candidates = []
        for row in p_rows:
            rc = row["cents"]
            rdate = row["date"]
            elig_ids = row["eligible"]

            eligible_local = [
                (i, b) for i, b in enumerate(p_batches)
                if b["id"] in elig_ids and b["date"] <= rdate <= window_end[b["id"]]
            ]

            candidates = []
            for i, b in eligible_local:
                if nets[b["id"]] == rc:
                    candidates.append(((b["id"],), 1 << i, b["merchant"]))
            for (i1, b1), (i2, b2) in combinations(eligible_local, 2):
                if b1["merchant"] != b2["merchant"]:
                    continue
                if nets[b1["id"]] + nets[b2["id"]] == rc:
                    key = tuple(sorted((b1["id"], b2["id"])))
                    candidates.append((key, (1 << i1) | (1 << i2), b1["merchant"]))

            # A non-null memo gives the exact unordered batch set.
            memo = row["memo"]
            if memo is not None:
                memo_set = frozenset(memo)
                if len(memo_set) in (1, 2):
                    candidates = [
                        c for c in candidates
                        if len(c[0]) == len(memo_set) and frozenset(c[0]) == memo_set
                    ]
                else:
                    candidates = []

            # Deduplicate answer keys (defensive; nets are positive so keys
            # are already unique, but duplicates cannot hurt).
            unique = {}
            for c in candidates:
                unique[c[0]] = c
            row_candidates.append([unique[k] for k in sorted(unique)])

        assignments = []  # list of (answers tuple, credits dict)
        if R == 0:
            assignments.append(((), {}))
        elif all(row_candidates):
            order = sorted(range(R), key=lambda r: (len(row_candidates[r]), r))
            cur_ans = [None] * R
            cur_credits = {}

            def dfs(pos, used):
                if pos == R:
                    assignments.append((tuple(cur_ans), dict(cur_credits)))
                    return
                r = order[pos]
                cents = p_rows[r]["cents"]
                for key, mask, merchant in row_candidates[r]:
                    if used & mask:
                        continue
                    cur_ans[r] = key
                    old = cur_credits.get(merchant, 0)
                    cur_credits[merchant] = old + cents
                    dfs(pos + 1, used | mask)
                    if old:
                        cur_credits[merchant] = old
                    else:
                        del cur_credits[merchant]
                    cur_ans[r] = None

            dfs(0, 0)

        n = len(assignments)
        full_mask = (1 << n) - 1 if n else 0
        credits_list = [a[1] for a in assignments]

        row_ans_masks = []
        for r in range(R):
            by_key = defaultdict(int)
            for ai, (ans_tuple, _credits) in enumerate(assignments):
                by_key[ans_tuple[r]] |= 1 << ai
            row_ans_masks.append(dict(by_key))

        get_F, get_contrib = _make_mask_evaluators(credits_list)

        f_full = get_F(full_mask) if n else 0

        row_delta1 = []
        best_delta = 0
        best_row = None
        for r in range(R):
            masks = row_ans_masks[r]
            if len(masks) > 1:
                worst_F = min(get_F(m) for m in masks.values())
                delta = worst_F - f_full
            else:
                delta = 0
            row_delta1.append(delta)
            if delta > best_delta:
                best_delta = delta
                best_row = r

        pools.append({
            "pid": pid,
            "row_ids": [row["id"] for row in p_rows],
            "row_ans_masks": row_ans_masks,
            "full_mask": full_mask,
            "f_full": f_full,
            "get_F": get_F,
            "get_contrib": get_contrib,
            "row_delta1": row_delta1,
            "best_delta": best_delta,
            "best_row": best_row,
        })

    P = len(pools)
    base_total = sum(pool["f_full"] for pool in pools)
    best_delta = [pool["best_delta"] for pool in pools]
    best_row = [pool["best_row"] for pool in pools]

    def best_other_for(pi):
        """Best single-question improvement available in another pool."""
        bd = 0
        bp = None
        br = None
        for pj in range(P):
            if pj == pi:
                continue
            if best_delta[pj] > bd:
                bd = best_delta[pj]
                bp = pj
                br = best_row[pj]
        return bd, bp, br

    # ------------------------------------------------------------------
    # Evaluate every possible first question under optimal adaptive play.
    # ------------------------------------------------------------------
    best_root_value = base_total
    best_root_question = None

    for pi, pool in enumerate(pools):
        R = len(pool["row_ids"])
        other_delta, _opj, _orj = best_other_for(pi)
        for ri in range(R):
            masks = pool["row_ans_masks"][ri]
            if len(masks) <= 1:
                continue

            worst_branch = None
            for mask in masks.values():
                F_S = pool["get_F"](mask)
                stop_value = base_total - pool["f_full"] + F_S

                best_cont = other_delta
                for r2 in range(R):
                    if r2 == ri:
                        continue
                    if len(pool["row_ans_masks"][r2]) <= 1:
                        continue
                    worst2 = None
                    for mask2 in pool["row_ans_masks"][r2].values():
                        inter = mask & mask2
                        if inter and (worst2 is None or pool["get_F"](inter) < worst2):
                            worst2 = pool["get_F"](inter)
                    if worst2 is not None:
                        delta2 = worst2 - F_S
                        if delta2 > best_cont:
                            best_cont = delta2

                branch_value = stop_value + best_cont
                if worst_branch is None or branch_value < worst_branch:
                    worst_branch = branch_value

            if worst_branch is None:
                worst_branch = base_total
            if worst_branch > best_root_value:
                best_root_value = worst_branch
                best_root_question = (pi, ri)

    # ------------------------------------------------------------------
    # Leaf pay maps: exactly the per-merchant maxima at that leaf.
    # ------------------------------------------------------------------
    def pay_node(state_masks):
        pay = {m: 0 for m in all_merchants}
        for pi, pool in enumerate(pools):
            for m, v in pool["get_contrib"](state_masks[pi]).items():
                pay[m] += v
        return {"pay": pay}

    # ------------------------------------------------------------------
    # Assemble the plan.
    # ------------------------------------------------------------------
    full_states = [pool["full_mask"] for pool in pools]

    if best_root_question is None:
        plan = pay_node(full_states)
    else:
        q_pi, q_ri = best_root_question
        q_pool = pools[q_pi]

        def then_after_first(state_mask):
            pool = pools[q_pi]
            R = len(pool["row_ids"])
            state_masks = list(full_states)
            state_masks[q_pi] = state_mask

            F_S = pool["get_F"](state_mask)
            stop_value = base_total - pool["f_full"] + F_S

            best_value = stop_value
            best_move = None  # (kind, pool_index, row_index)

            od, opj, orj = best_other_for(q_pi)
            if od > 0:
                best_value = stop_value + od
                best_move = ("other", opj, orj)

            for r2 in range(R):
                if r2 == q_ri:
                    continue
                if len(pool["row_ans_masks"][r2]) <= 1:
                    continue
                worst2 = None
                for mask2 in pool["row_ans_masks"][r2].values():
                    inter = state_mask & mask2
                    if inter:
                        fv = pool["get_F"](inter)
                        if worst2 is None or fv < worst2:
                            worst2 = fv
                if worst2 is not None:
                    val = stop_value + (worst2 - F_S)
                    if val > best_value:
                        best_value = val
                        best_move = ("same", q_pi, r2)

            if best_move is None:
                return pay_node(state_masks)

            kind, pj, rj = best_move
            target = pools[pj]
            qid = target["row_ids"][rj]
            branches = []
            for key in sorted(target["row_ans_masks"][rj]):
                sub_mask = target["row_ans_masks"][rj][key]
                if kind == "same":
                    sub_mask = state_mask & sub_mask
                    if not sub_mask:
                        continue
                leaf = list(state_masks)
                leaf[pj] = sub_mask
                branches.append({"batches": list(key), "then": pay_node(leaf)})
            return {"ask": qid, "branches": branches}

        branches = []
        for key in sorted(q_pool["row_ans_masks"][q_ri]):
            mask = q_pool["row_ans_masks"][q_ri][key]
            branches.append({"batches": list(key), "then": then_after_first(mask)})
        plan = {"ask": q_pool["row_ids"][q_ri], "branches": branches}

    return {
        "net": {bid: nets[bid] for bid in sorted(nets)},
        "closing": {m: closing[m] for m in sorted(closing)},
        "plan": plan,
    }
