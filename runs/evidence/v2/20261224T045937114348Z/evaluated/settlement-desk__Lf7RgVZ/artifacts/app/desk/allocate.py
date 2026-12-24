"""Per-pool feasible allocation analysis.

A pool constrains only its own batches and deposits, so every pool can be
solved independently.  For one pool we determine

* the eligible batches of each included deposit (same pool, whitelisted,
  deposited between the batch date and its second following business day,
  and consistent with a memo when one is given),
* the candidate batch sets of each deposit: one or two distinct whole eligible
  batches of a single merchant whose nets sum exactly to the deposit,
* every full feasible local assignment: each deposit explained, each batch
  used at most once,
* the distinct feasible answers of each deposit and the merchant credited by
  each of those answers.

Enumeration is a subset dynamic program over the pool's included batches, so
it stays fast even when many candidate sets overlap.
"""

__all__ = ["analyze_pool", "eligible_batches", "candidate_sets"]

_DP_BITS = 15  # bitmask DP while a pool has at most this many batches


def eligible_batches(row, pool_batches, calendar):
    """Whole eligible batches for one included deposit row."""
    whitelist = row.get("eligible")
    when = row["date"]
    out = []
    for batch in pool_batches:
        if whitelist is not None and batch["id"] not in whitelist:
            continue
        start, end = calendar.window(batch["date"])
        if when < start or when > end:
            continue
        out.append(batch)
    return out


def candidate_sets(row, eligible, net):
    """Every one-or-two batch set of one merchant whose nets sum to the row."""
    target = row["cents"]
    found = set()
    count = len(eligible)
    for i in range(count):
        first = eligible[i]
        first_net = net.get(first["id"], 0)
        if first_net == target:
            found.add((first["id"],))
        for j in range(i + 1, count):
            second = eligible[j]
            if second["merchant"] != first["merchant"]:
                continue
            if first_net + net.get(second["id"], 0) == target:
                found.add(tuple(sorted((first["id"], second["id"]))))
    memo = row.get("memo")
    if memo is not None:
        wanted = tuple(sorted(set(memo)))
        found = set(c for c in found if c == wanted)
    return sorted(found)


# ---------------------------------------------------------------------------
# full local assignment enumeration
# ---------------------------------------------------------------------------
def _assignments_backtrack(candidate_lists):
    """MRV backtracking enumeration, used for pools with many batches."""
    row_count = len(candidate_lists)
    for cands in candidate_lists:
        if not cands:
            return []
    used = set()
    chosen = [None] * row_count
    results = []

    def recurse(depth):
        if depth == row_count:
            results.append(tuple(chosen))
            return
        best_row = -1
        best_options = None
        for i in range(row_count):
            if chosen[i] is not None:
                continue
            options = []
            for cand in candidate_lists[i]:
                if not any(bid in used for bid in cand):
                    options.append(cand)
            if best_options is None or len(options) < len(best_options):
                best_row = i
                best_options = options
                if not options:
                    return
        for cand in best_options:
            chosen[best_row] = cand
            used.update(cand)
            recurse(depth + 1)
            for bid in cand:
                used.discard(bid)
            chosen[best_row] = None

    recurse(0)
    return results


def _assignments_bitmask(candidate_lists, batch_ids):
    """Enumerate full assignments with a subset DP over the pool's batches."""
    row_count = len(candidate_lists)
    if row_count == 0:
        return [()]
    if any(not cands for cands in candidate_lists):
        return []
    bit_of = dict((bid, 1 << pos) for pos, bid in enumerate(batch_ids))
    masks = []
    for cands in candidate_lists:
        encoded = []
        for cand in cands:
            mask = 0
            for bid in cand:
                mask |= bit_of[bid]
            encoded.append((mask, cand))
        masks.append(encoded)

    # can_finish[i] caches whether rows i..end can still be explained given the
    # batches already used.  This prunes dead prefixes and keeps enumeration
    # proportional to the number of complete assignments.
    memo = {}

    def can_finish(i, used):
        if i == row_count:
            return True
        key = (i, used)
        hit = memo.get(key)
        if hit is not None:
            return hit
        result = False
        for mask, _cand in masks[i]:
            if used & mask:
                continue
            if can_finish(i + 1, used | mask):
                result = True
                break
        memo[key] = result
        return result

    if not can_finish(0, 0):
        return []

    results = []
    chosen = [None] * row_count

    def walk(i, used):
        if i == row_count:
            results.append(tuple(chosen))
            return
        for mask, cand in masks[i]:
            if used & mask:
                continue
            combined = used | mask
            if not can_finish(i + 1, combined):
                continue
            chosen[i] = cand
            walk(i + 1, combined)
        chosen[i] = None

    walk(0, 0)
    return results


def _enumerate_assignments(candidate_lists, batch_ids):
    if any(not cands for cands in candidate_lists):
        return []
    if len(batch_ids) <= _DP_BITS:
        return _assignments_bitmask(candidate_lists, batch_ids)
    return _assignments_backtrack(candidate_lists)


# ---------------------------------------------------------------------------
# pool analysis
# ---------------------------------------------------------------------------
def analyze_pool(pool_name, pool_batches, bank_rows, calendar, net):
    """Analyze one pool and return its model (see module docstring)."""
    batch_by_id = dict((b["id"], b) for b in pool_batches)
    row_ids = [row["id"] for row in bank_rows]

    candidate_lists = []
    for row in bank_rows:
        eligible = eligible_batches(row, pool_batches, calendar)
        candidate_lists.append(candidate_sets(row, eligible, net))

    batch_ids = sorted(batch_by_id)
    assignments = _enumerate_assignments(candidate_lists, batch_ids)

    row_count = len(row_ids)
    row_answers = []
    for i in range(row_count):
        seen = set()
        for assignment in assignments:
            seen.add(assignment[i])
        row_answers.append(sorted(seen))

    answer_index = []
    for i in range(row_count):
        answer_index.append(
            dict((cand, pos) for pos, cand in enumerate(row_answers[i]))
        )

    indexed = []
    for assignment in assignments:
        indexed.append(
            tuple(answer_index[i][assignment[i]] for i in range(row_count))
        )

    # Payout shape of every answer: (crediting merchant, deposit cents).
    merchant_set = set()
    row_answer_merchant = []
    for i in range(row_count):
        merchants = []
        for cand in row_answers[i]:
            merchant = batch_by_id[cand[0]]["merchant"]
            merchants.append(merchant)
            merchant_set.add(merchant)
        row_answer_merchant.append(merchants)
    merchants = sorted(merchant_set)
    merchant_pos = dict((m, pos) for pos, m in enumerate(merchants))

    cents = [row["cents"] for row in bank_rows]
    assign_pay = []
    for assignment in indexed:
        pay = [0] * len(merchants)
        for i in range(row_count):
            merchant = row_answer_merchant[i][assignment[i]]
            pay[merchant_pos[merchant]] += cents[i]
        assign_pay.append(tuple(pay))

    # Bitmask of assignments producing each answer of each row.
    row_masks = []
    for i in range(row_count):
        masks = [0] * len(row_answers[i])
        for k, assignment in enumerate(indexed):
            masks[assignment[i]] |= 1 << k
        row_masks.append(masks)

    return {
        "name": pool_name,
        "row_ids": row_ids,
        "row_cents": cents,
        "row_answers": row_answers,
        "row_masks": row_masks,
        "merchants": merchants,
        "assign_pay": assign_pay,
        "assignments": indexed,
        "full_mask": (1 << len(indexed)) - 1,
    }
