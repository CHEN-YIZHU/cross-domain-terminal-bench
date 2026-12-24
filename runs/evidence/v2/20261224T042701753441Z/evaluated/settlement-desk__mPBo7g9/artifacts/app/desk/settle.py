"""Reconstruct the closing books and build an optimal adaptive bank-lookup plan.

All money values are integer cents.  ``settle(files)`` returns one plain
JSON-compatible dictionary with the keys::

    net        reconstructed net for every included batch
    closing    every merchant's closing reserve
    unqueried  every merchant's guaranteed payout before any bank lookup
    options    for each included deposit, every batch set that can explain it
    plan       adaptive decision tree using at most two bank lookups per path

The heavy part is the two-question contingency plan.  Pools of batches are
independent apart from the two-question budget, so the value of any knowledge
state splits additively per pool; the planner below uses that fact to combine
pool-level one-query values without enumerating the global Cartesian product.
"""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta


# --------------------------------------------------------------------------
# CSV helpers
# --------------------------------------------------------------------------

def _read(files, name):
    text = files.get(name)
    if text is None:
        for key in files:
            if key.rsplit("/", 1)[-1] == name:
                text = files[key]
                break
    if not text:
        return []
    if text[0] == "\ufeff":
        text = text[1:]
    return list(csv.DictReader(io.StringIO(text, newline="")))


def _s(value):
    if value is None:
        return ""
    return value.strip()


def _i(value):
    return int(_s(value))


def _d(value):
    return date.fromisoformat(_s(value))


# --------------------------------------------------------------------------
# Calendar helper
# --------------------------------------------------------------------------

def _second_business_day(start, holidays):
    """Second business day strictly after *start* (weekends/holidays skipped)."""
    d = start
    count = 0
    step = timedelta(days=1)
    while count < 2:
        d = d + step
        if d.weekday() < 5 and d not in holidays:
            count += 1
    return d


# --------------------------------------------------------------------------
# Reading the contractual books
# --------------------------------------------------------------------------

def _parse_merchants(files):
    res = {}
    for row in _read(files, "merchants.csv"):
        res[_s(row.get("merchant"))] = _i(row.get("opening"))
    return res


def _parse_batches(files, cutoff):
    batches = {}
    for row in _read(files, "batches.csv"):
        bid = _s(row.get("id"))
        bdate = _d(row.get("date"))
        if bdate > cutoff:
            continue
        batches[bid] = (_s(row.get("pool")), _s(row.get("merchant")), bdate)
    return batches


def _parse_events(files, cutoff, batches):
    """Winning posted event rows that survive the cutoff rules.

    Flow per event id: drop revisions received after cutoff, take the highest
    remaining revision, drop void winners (never falling back), then apply the
    event date / batch cutoff rules to that winning row only.
    """
    winners = {}
    for fname in ("transactions.csv", "refunds.csv", "reserves.csv"):
        for row in _read(files, fname):
            if _d(row.get("received")) > cutoff:
                continue
            eid = _s(row.get("id"))
            rev = _i(row.get("revision"))
            prev = winners.get(eid)
            if prev is None or rev > prev[0]:
                winners[eid] = (rev, row)

    effective = []
    for _eid, (_rev, row) in winners.items():
        if _s(row.get("status")) != "posted":
            continue
        if _d(row.get("date")) > cutoff:
            continue
        bid = _s(row.get("batch"))
        if bid not in batches:
            continue
        effective.append((bid, _s(row.get("kind")), _i(row.get("cents"))))
    return effective


def _reconstruct(files):
    close_rows = _read(files, "close.csv")
    cutoff = _d(close_rows[0].get("cutoff")) if close_rows else date.min
    holidays = set()
    for row in _read(files, "holidays.csv"):
        holidays.add(_d(row.get("date")))

    openings = _parse_merchants(files)
    batches = _parse_batches(files, cutoff)
    events = _parse_events(files, cutoff, batches)

    net = {bid: 0 for bid in batches}
    reserve_adj = {m: 0 for m in openings}
    for bid, kind, cents in events:
        if kind == "sale":
            net[bid] += cents
        elif kind == "refund":
            net[bid] -= cents
        elif kind == "fee":
            net[bid] -= cents
        elif kind == "hold":
            net[bid] -= cents
            merchant = batches[bid][1]
            reserve_adj[merchant] = reserve_adj.get(merchant, 0) + cents
        elif kind == "release":
            net[bid] += cents
            merchant = batches[bid][1]
            reserve_adj[merchant] = reserve_adj.get(merchant, 0) - cents

    all_merchants = set(openings)
    all_merchants.update(info[1] for info in batches.values())
    all_merchants.update(reserve_adj)
    closing = {m: openings.get(m, 0) + reserve_adj.get(m, 0)
               for m in sorted(all_merchants)}

    return cutoff, holidays, batches, net, closing, sorted(all_merchants)


def _parse_deposits(files, cutoff):
    deposits = []
    for row in _read(files, "bank.csv"):
        ddate = _d(row.get("date"))
        if ddate > cutoff:
            continue
        eligible = frozenset(
            tok.strip()
            for tok in _s(row.get("eligible")).split("|")
            if tok.strip()
        )
        memo_raw = _s(row.get("memo"))
        if memo_raw:
            memo = [tok.strip() for tok in memo_raw.split("|") if tok.strip()]
        else:
            memo = None
        deposits.append({
            "id": _s(row.get("id")),
            "pool": _s(row.get("pool")),
            "date": ddate,
            "cents": _i(row.get("cents")),
            "eligible": eligible,
            "memo": memo,
        })
    return deposits


# --------------------------------------------------------------------------
# Candidate explanations for one deposit
# --------------------------------------------------------------------------

def _deposit_options(dep, batches, net, holidays):
    pool = dep["pool"]
    ddate = dep["date"]
    cents = dep["cents"]

    eligible = []
    for bid in dep["eligible"]:
        info = batches.get(bid)
        if info is None:
            continue
        bpool, _merchant, bdate = info
        if bpool != pool:
            continue
        if ddate < bdate:
            continue
        if ddate > _second_business_day(bdate, holidays):
            continue
        eligible.append(bid)

    def valid_set(ids):
        if not (1 <= len(ids) <= 2):
            return False
        if len(set(ids)) != len(ids):
            return False
        if len({batches[b][1] for b in ids}) != 1:
            return False
        return sum(net[b] for b in ids) == cents

    if dep["memo"] is not None:
        ids = tuple(dep["memo"])
        if (len(ids) == len(set(ids)) and set(ids) <= set(eligible)
                and valid_set(ids)):
            return [frozenset(ids)]

    found = {}
    for b in eligible:
        if net[b] == cents:
            found[frozenset((b,))] = True
    for i in range(len(eligible)):
        bi = eligible[i]
        mi = batches[bi][1]
        ni = net[bi]
        for j in range(i + 1, len(eligible)):
            bj = eligible[j]
            if batches[bj][1] != mi:
                continue
            if ni + net[bj] == cents:
                found[frozenset((bi, bj))] = True
    options = list(found)
    options.sort(key=lambda fs: (len(fs), sorted(fs)))
    return options


# --------------------------------------------------------------------------
# Per-pool feasible assignments
# --------------------------------------------------------------------------

def _enumerate_assignments(option_sets):
    n = len(option_sets)
    results = []
    chosen = [0] * n

    def rec(i, used):
        if i == n:
            results.append(tuple(chosen))
            return
        for oi, opt in enumerate(option_sets[i]):
            if opt & used:
                continue
            chosen[i] = oi
            rec(i + 1, used | opt)

    rec(0, frozenset())
    return results


def _build_pool(pool_id, pool_deps, batches):
    dep_ids = [d["id"] for d in pool_deps]
    dep_cents = [d["cents"] for d in pool_deps]
    option_sets = [d["options"] for d in pool_deps]

    assignments = _enumerate_assignments(option_sets)

    merchants = set()
    for v in assignments:
        for pos, oi in enumerate(v):
            opt = option_sets[pos][oi]
            merchants.add(batches[next(iter(opt))][1])
    mlist = tuple(sorted(merchants))
    mpos = {m: k for k, m in enumerate(mlist)}

    vecs = []
    for v in assignments:
        vec = [0] * len(mlist)
        for pos, oi in enumerate(v):
            opt = option_sets[pos][oi]
            merchant = batches[next(iter(opt))][1]
            vec[mpos[merchant]] += dep_cents[pos]
        vecs.append(tuple(vec))

    option_masks = []
    for pos, opts in enumerate(option_sets):
        masks = [0] * len(opts)
        for ai, v in enumerate(assignments):
            masks[v[pos]] |= (1 << ai)
        option_masks.append(masks)

    return {
        "id": pool_id,
        "dep_ids": dep_ids,
        "dep_cents": dep_cents,
        "options": option_sets,
        "option_masks": option_masks,
        "all_mask": (1 << len(assignments)) - 1,
        "merchants": mlist,
        "vecs": vecs,
        "cache": {},
    }


def _pool_vec(pool, mask):
    """Component-wise minimum credit vector over the given assignment mask.

    Returns ``(vector_tuple, sum_of_vector)``.
    """
    cache = pool["cache"]
    got = cache.get(mask)
    if got is not None:
        return got
    mlen = len(pool["merchants"])
    vecs = pool["vecs"]
    res = None
    mm = mask
    while mm:
        lsb = mm & -mm
        idx = lsb.bit_length() - 1
        mm ^= lsb
        av = vecs[idx]
        if res is None:
            res = list(av)
        else:
            for k in range(mlen):
                if av[k] < res[k]:
                    res[k] = av[k]
    if res is None:
        res = [0] * mlen
    out = (tuple(res), sum(res))
    cache[mask] = out
    return out


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------

def settle(files):
    cutoff, holidays, batches, net, closing, all_merchants = _reconstruct(files)

    deposits = _parse_deposits(files, cutoff)
    for dep in deposits:
        dep["options"] = _deposit_options(dep, batches, net, holidays)

    pool_ids = set(info[0] for info in batches.values())
    pool_ids.update(d["pool"] for d in deposits)
    by_pool = {pid: [] for pid in pool_ids}
    for dep in deposits:
        by_pool[dep["pool"]].append(dep)

    pools = []
    for pid in sorted(pool_ids):
        deps = sorted(by_pool[pid], key=lambda d: d["id"])
        pools.append(_build_pool(pid, deps, batches))

    # ---------------------------------------------------------------- state
    base_vec = {m: 0 for m in all_merchants}
    full_vecs = []
    full_scores = []
    for pool in pools:
        vec, score = _pool_vec(pool, pool["all_mask"])
        full_vecs.append(vec)
        full_scores.append(score)
        for k, m in enumerate(pool["merchants"]):
            base_vec[m] += vec[k]
    base_total = sum(base_vec.values())

    def total_of(restrictions):
        t = base_total
        for pi, mask in restrictions:
            t += _pool_vec(pools[pi], mask)[1] - full_scores[pi]
        return t

    def pay_of(restrictions):
        pay = dict(base_vec)
        for pi, mask in restrictions:
            pool = pools[pi]
            nv = _pool_vec(pool, mask)[0]
            fv = full_vecs[pi]
            for k, m in enumerate(pool["merchants"]):
                pay[m] += nv[k] - fv[k]
        return {m: pay[m] for m in all_merchants}

    def answers_under(pi, pos, mask):
        pool = pools[pi]
        out = []
        for oi, om in enumerate(pool["option_masks"][pos]):
            nm = mask & om
            if nm:
                out.append((oi, nm))
        return out

    # ------------------------------------------- per-pool single-query values
    # full_answers[pi][pos] = answers reachable from an unconstrained pool
    full_answers = []
    for pi, pool in enumerate(pools):
        rows = []
        for pos in range(len(pool["dep_ids"])):
            rows.append(answers_under(pi, pos, pool["all_mask"]))
        full_answers.append(rows)

    # Best single question per pool (from the unconstrained pool state).
    single_gain = [0] * len(pools)
    single_choice = [None] * len(pools)
    for pi, pool in enumerate(pools):
        best_val = full_scores[pi]
        best_choice = None
        for pos, ans in enumerate(full_answers[pi]):
            if len(ans) <= 1:
                continue
            worst = min(_pool_vec(pool, nm)[1] for _oi, nm in ans)
            if worst > best_val:
                best_val = worst
                best_choice = pos
        single_gain[pi] = best_val - full_scores[pi]
        single_choice[pi] = best_choice

    # For each pool, the best one-query gain available in a *different* pool.
    best_other_gain = [0] * len(pools)
    best_other_pool = [None] * len(pools)
    for pi in range(len(pools)):
        g = 0
        choice = None
        for pj in range(len(pools)):
            if pj == pi:
                continue
            if single_gain[pj] > g:
                g = single_gain[pj]
                choice = pj
        best_other_gain[pi] = g
        best_other_pool[pi] = choice

    def best_second(pi, mask):
        """Best value / action with one lookup left in pool *pi* restricted."""
        pool = pools[pi]
        score = _pool_vec(pool, mask)[1]
        stop_total = base_total - full_scores[pi] + score
        best_val = stop_total
        best_action = ("stop",)
        for pos, ans in enumerate(full_answers[pi]):
            sub = answers_under(pi, pos, mask)
            if len(sub) <= 1:
                continue
            worst = min(_pool_vec(pool, nm)[1] for _oi, nm in sub)
            val = base_total - full_scores[pi] + worst
            if val > best_val:
                best_val = val
                best_action = ("same", pos, sub)
        if best_other_gain[pi] > 0:
            val = stop_total + best_other_gain[pi]
            if val > best_val:
                pj = best_other_pool[pi]
                posj = single_choice[pj]
                best_val = val
                best_action = ("other", pj, posj, full_answers[pj][posj])
        return best_val, best_action

    # ------------------------------------------------------------- root
    best_root_val = base_total
    best_root = None
    for pi, pool in enumerate(pools):
        for pos, ans in enumerate(full_answers[pi]):
            if len(ans) <= 1:
                continue
            worst = None
            for _oi, nm in ans:
                v, _act = best_second(pi, nm)
                if worst is None or v < worst:
                    worst = v
            if worst > best_root_val:
                best_root_val = worst
                best_root = (pi, pos)

    # ------------------------------------------------------- build the plan
    def leaf(restrictions):
        return {"pay": pay_of(restrictions)}

    def branch_set(pi, pos, oi):
        return sorted(pools[pi]["options"][pos][oi])

    if best_root is None:
        plan = {"pay": pay_of([])}
    else:
        pi, pos = best_root
        branches = []
        for oi, nm in full_answers[pi][pos]:
            _val, action = best_second(pi, nm)
            if action[0] == "stop":
                then = leaf(((pi, nm),))
            elif action[0] == "same":
                _tag, pos2, sub = action
                sub_branches = []
                for oi2, nm2 in sub:
                    sub_branches.append({
                        "batches": branch_set(pi, pos2, oi2),
                        "then": leaf(((pi, nm2),)),
                    })
                then = {"ask": pools[pi]["dep_ids"][pos2],
                        "branches": sub_branches}
            else:
                _tag, pj, posj, ansj = action
                sub_branches = []
                for oi2, nm2 in ansj:
                    sub_branches.append({
                        "batches": branch_set(pj, posj, oi2),
                        "then": leaf(((pi, nm), (pj, nm2))),
                    })
                then = {"ask": pools[pj]["dep_ids"][posj],
                        "branches": sub_branches}
            branches.append({
                "batches": branch_set(pi, pos, oi),
                "then": then,
            })
        plan = {"ask": pools[pi]["dep_ids"][pos], "branches": branches}

    # ------------------------------------------------------------ workpapers
    options_out = {}
    for pi, pool in enumerate(pools):
        for pos, dep_id in enumerate(pool["dep_ids"]):
            listed = []
            seen = set()
            for oi, om in enumerate(pool["option_masks"][pos]):
                if not om:
                    continue
                key = tuple(branch_set(pi, pos, oi))
                if key in seen:
                    continue
                seen.add(key)
                listed.append(list(key))
            options_out[dep_id] = listed
    # deposits that produced no feasible explanation at all (contract says none)
    for dep in deposits:
        options_out.setdefault(dep["id"], [])

    return {
        "net": {bid: net[bid] for bid in sorted(net)},
        "closing": {m: closing[m] for m in all_merchants},
        "unqueried": {m: base_vec[m] for m in all_merchants},
        "options": {k: options_out[k] for k in sorted(options_out)},
        "plan": plan,
    }
