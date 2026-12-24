"""Two-receipt settlement desk.

The public entry point is ``settle(case)``.  The module reconstructs the
included books, enumerates the feasible local explanations for every pool,
and builds a depth-at-most-two adaptive receipt plan that maximises the
worst-case guaranteed payment.
"""

from datetime import date, timedelta
from functools import lru_cache


_SIGNS = {
    "sale": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
    "release": 1,
}


def _business_day(date_value, holidays):
    return date_value.weekday() < 5 and date_value not in holidays


def _second_business_day_after(start, holidays):
    current = start
    count = 0
    while count < 2:
        current += timedelta(days=1)
        if _business_day(current, holidays):
            count += 1
    return current


def settle(case):
    cutoff = date.fromisoformat(case["cutoff"])
    holidays = {date.fromisoformat(day) for day in case.get("holidays", [])}

    opening = {merchant: int(cents) for merchant, cents in case["opening"].items()}
    merchants = list(opening.keys())
    known_merchants = set(merchants)

    # ------------------------------------------------------------------
    # Reconstruct included batches and their nets / closing reserves.
    # ------------------------------------------------------------------
    included = {}
    batch_date = {}
    batch_pool = {}
    batch_merchant = {}

    for batch in case.get("batches", []):
        bdate = date.fromisoformat(batch["date"])
        if bdate <= cutoff:
            bid = batch["id"]
            included[bid] = batch
            batch_date[bid] = bdate
            batch_pool[bid] = batch["pool"]
            batch_merchant[bid] = batch["merchant"]
            if batch["merchant"] not in known_merchants:
                known_merchants.add(batch["merchant"])
                merchants.append(batch["merchant"])

    nets = {bid: 0 for bid in included}
    holds = {merchant: 0 for merchant in merchants}
    releases = {merchant: 0 for merchant in merchants}

    seen_event_ids = set()
    for event in case.get("events", []):
        event_id = event["id"]
        if event_id in seen_event_ids:
            continue
        seen_event_ids.add(event_id)

        if date.fromisoformat(event["date"]) > cutoff:
            continue

        bid = event["batch"]
        if bid not in included:
            continue

        cents = int(event["cents"])
        kind = event["kind"]
        nets[bid] += _SIGNS.get(kind, 0) * cents

        merchant = batch_merchant[bid]
        if kind == "hold":
            holds[merchant] += cents
        elif kind == "release":
            releases[merchant] += cents

    closing = {
        merchant: opening.get(merchant, 0) + holds.get(merchant, 0) - releases.get(merchant, 0)
        for merchant in merchants
    }

    # ------------------------------------------------------------------
    # Group included batches and included bank rows by pool.
    # ------------------------------------------------------------------
    pool_batches = {}
    for bid, pool in batch_pool.items():
        pool_batches.setdefault(pool, []).append(bid)

    pool_bank = {pool: [] for pool in pool_batches}
    for bank_row in case.get("bank", []):
        bank_date = date.fromisoformat(bank_row["date"])
        if bank_date > cutoff:
            continue
        pool_bank.setdefault(bank_row["pool"], []).append((bank_row, bank_date))

    for pool in pool_bank:
        pool_batches.setdefault(pool, [])

    # ------------------------------------------------------------------
    # Build one independent local model per pool.
    # ------------------------------------------------------------------
    models = []

    for pool, batch_list in pool_batches.items():
        batch_index = {bid: idx for idx, bid in enumerate(batch_list)}

        local_rows = []
        for bank_row, bank_date in pool_bank.get(pool, []):
            eligible = set(bank_row.get("eligible") or [])
            eligible_batches = []
            for bid in batch_list:
                if bid not in eligible:
                    continue
                bdate = batch_date[bid]
                if bdate <= bank_date <= _second_business_day_after(bdate, holidays):
                    eligible_batches.append(bid)

            deposit_cents = int(bank_row["cents"])
            raw_options = []

            # One-batch explanations.
            for bid in eligible_batches:
                if nets[bid] == deposit_cents:
                    raw_options.append((bid,))

            # Two-batch explanations, both belonging to the same merchant.
            n_eligible = len(eligible_batches)
            for i in range(n_eligible):
                first = eligible_batches[i]
                first_merchant = batch_merchant[first]
                first_net = nets[first]
                for j in range(i + 1, n_eligible):
                    second = eligible_batches[j]
                    if batch_merchant[second] != first_merchant:
                        continue
                    if first_net + nets[second] == deposit_cents:
                        raw_options.append((first, second))

            # Canonical options (unordered batch sets, no duplicates).
            options = []
            seen_options = set()
            for option_batches in raw_options:
                canonical = tuple(sorted(option_batches))
                if canonical not in seen_options:
                    seen_options.add(canonical)
                    options.append(canonical)

            # A non-null memo gives the exact unordered batch list and must
            # also satisfy every eligibility/merchant/amount condition.
            memo = bank_row.get("memo")
            if memo is not None:
                memo_tuple = tuple(sorted(memo))
                options = [option for option in options if option == memo_tuple]

            option_info = []
            for option in options:
                merchant = batch_merchant[option[0]]
                mask = 0
                for bid in option:
                    mask |= 1 << batch_index[bid]
                option_info.append((option, mask, merchant, deposit_cents))

            local_rows.append({
                "id": bank_row["id"],
                "cents": deposit_cents,
                "options": option_info,
            })

        n_rows = len(local_rows)

        # Enumerate all feasible local assignments.  A batch can be used at
        # most once; every row is explained by exactly one available option.
        @lru_cache(maxsize=None)
        def feasible(row_index, used_mask):
            if row_index == n_rows:
                return True
            for _, option_mask, _, _ in local_rows[row_index]["options"]:
                if option_mask & used_mask:
                    continue
                if feasible(row_index + 1, used_mask | option_mask):
                    return True
            return False

        assignments = []

        def enumerate_assignments(row_index, used_mask, chosen):
            if row_index == n_rows:
                assignments.append(tuple(chosen))
                return
            for option_index, (_, option_mask, _, _) in enumerate(local_rows[row_index]["options"]):
                if option_mask & used_mask:
                    continue
                if feasible(row_index + 1, used_mask | option_mask):
                    chosen.append(option_index)
                    enumerate_assignments(row_index + 1, used_mask | option_mask, chosen)
                    chosen.pop()

        if n_rows == 0:
            assignments = [()]
        else:
            enumerate_assignments(0, 0, [])

        # Merchants whose credits can vary in this pool.
        relevant_merchants = []
        for row in local_rows:
            for _, _, merchant, _ in row["options"]:
                if merchant not in relevant_merchants:
                    relevant_merchants.append(merchant)

        # Credit vector for every local assignment.
        credit_vectors = []
        for assignment in assignments:
            credits = {merchant: 0 for merchant in relevant_merchants}
            for row_index, option_index in enumerate(assignment):
                _, _, merchant, cents = local_rows[row_index]["options"][option_index]
                credits[merchant] += cents
            credit_vectors.append([credits[merchant] for merchant in relevant_merchants])

        n_assignments = len(assignments)
        full_mask = (1 << n_assignments) - 1

        # For each bank row: its possible answers and the assignment mask
        # consistent with each answer.
        row_answers = []
        for row_index in range(n_rows):
            by_option = {}
            for assignment_index, assignment in enumerate(assignments):
                option_index = assignment[row_index]
                by_option[option_index] = by_option.get(option_index, 0) | (1 << assignment_index)
            answers = []
            for option_index, answer_mask in by_option.items():
                option = local_rows[row_index]["options"][option_index][0]
                answers.append((option, answer_mask))
            row_answers.append(answers)

        vector_cache = {}
        value_cache = {}

        def min_credits(assignment_mask, _credits=credit_vectors,
                        _merchants=relevant_merchants, _cache=vector_cache):
            cached = _cache.get(assignment_mask)
            if cached is not None:
                return cached

            k = len(_merchants)
            result = {}
            if k:
                minima = [None] * k
                remaining = assignment_mask
                while remaining:
                    low_bit = remaining & -remaining
                    assignment_index = low_bit.bit_length() - 1
                    remaining -= low_bit
                    vector = _credits[assignment_index]
                    if minima[0] is None:
                        minima = vector[:]
                    else:
                        for z in range(k):
                            if vector[z] < minima[z]:
                                minima[z] = vector[z]
                if minima[0] is None:
                    minima = [0] * k
                for z in range(k):
                    result[_merchants[z]] = minima[z]

            _cache[assignment_mask] = result
            return result

        def guaranteed_value(assignment_mask, _min_credits=min_credits,
                             _cache=value_cache):
            cached = _cache.get(assignment_mask)
            if cached is not None:
                return cached
            value = sum(_min_credits(assignment_mask).values())
            _cache[assignment_mask] = value
            return value

        models.append({
            "pool": pool,
            "rows": local_rows,
            "assignments": assignments,
            "n_assignments": n_assignments,
            "full_mask": full_mask,
            "row_answers": row_answers,
            "min_credits": min_credits,
            "guaranteed_value": guaranteed_value,
            "base_value": guaranteed_value(full_mask),
            "relevant_merchants": relevant_merchants,
        })

    # ------------------------------------------------------------------
    # Optimise the two-question adaptive plan across independent pools.
    # ------------------------------------------------------------------
    global_base = sum(model["base_value"] for model in models)

    # best_single[model_index][row_index] = (gain, row_index) at full state.
    best_single = []
    for model in models:
        row_best = []
        base_value = model["base_value"]
        for row_index, answers in enumerate(model["row_answers"]):
            if len(answers) <= 1:
                row_best.append((0, row_index))
            else:
                worst = min(model["guaranteed_value"](mask) for _, mask in answers)
                row_best.append((worst - base_value, row_index))
        best_single.append(row_best)

    best_value = global_base              # stop without asking anything
    best_first = None                     # (model_index, row_index)

    for model_index, model in enumerate(models):
        base_value = model["base_value"]
        for row_index, answers in enumerate(model["row_answers"]):
            if len(answers) <= 1:
                continue

            worst_outcome = None
            for _, answer_mask in answers:
                value_after_first = model["guaranteed_value"](answer_mask)
                gain_first = value_after_first - base_value

                # Best second question in the same pool under answer_mask.
                same_pool_gain = 0
                for second_row, second_answers in enumerate(model["row_answers"]):
                    if second_row == row_index:
                        continue
                    consistent = []
                    for _, second_mask in second_answers:
                        intersection = answer_mask & second_mask
                        if intersection:
                            consistent.append(intersection)
                    if not consistent:
                        continue
                    second_worst = min(model["guaranteed_value"](mask) for mask in consistent)
                    gain = second_worst - value_after_first
                    if gain > same_pool_gain:
                        same_pool_gain = gain

                # Best second question in another pool (unaffected by this
                # answer, because pools are independent).
                other_pool_gain = 0
                for other_index in range(len(models)):
                    if other_index == model_index:
                        continue
                    for gain, _ in best_single[other_index]:
                        if gain > other_pool_gain:
                            other_pool_gain = gain

                best_second_gain = max(0, same_pool_gain, other_pool_gain)
                outcome = global_base + gain_first + best_second_gain
                if worst_outcome is None or outcome < worst_outcome:
                    worst_outcome = outcome

            if worst_outcome > best_value:
                best_value = worst_outcome
                best_first = (model_index, row_index)

    def make_leaf(model_masks):
        pay = {merchant: 0 for merchant in merchants}
        for model, assignment_mask in zip(models, model_masks):
            credits = model["min_credits"](assignment_mask)
            for merchant, cents in credits.items():
                pay[merchant] += cents
        return {"pay": pay}

    def build_second_question(first_model_index, answer_mask, first_row_index):
        model = models[first_model_index]
        value_after_first = model["guaranteed_value"](answer_mask)

        candidates = []  # (worst-case gain, type, index)

        # Same-pool second question.
        for second_row, second_answers in enumerate(model["row_answers"]):
            if second_row == first_row_index:
                continue
            consistent = []
            for _, second_mask in second_answers:
                intersection = answer_mask & second_mask
                if intersection:
                    consistent.append(intersection)
            if not consistent:
                continue
            worst_second = min(model["guaranteed_value"](mask) for mask in consistent)
            gain = worst_second - value_after_first
            if gain > 0:
                candidates.append((gain, 0, second_row))

        # Another-pool second question.
        for other_index, other_model in enumerate(models):
            if other_index == first_model_index:
                continue
            best_gain = -1
            best_row = None
            for gain, row_index in best_single[other_index]:
                if gain > best_gain:
                    best_gain = gain
                    best_row = row_index
            if best_gain > 0:
                candidates.append((best_gain, 1, other_index))

        # If no second question improves the worst case, stop here.
        if not candidates:
            masks = [m["full_mask"] for m in models]
            masks[first_model_index] = answer_mask
            return make_leaf(masks)

        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        _, kind, selected = candidates[0]

        if kind == 0:
            second_row = selected
            branches = []
            for option, second_mask in model["row_answers"][second_row]:
                intersection = answer_mask & second_mask
                if not intersection:
                    continue
                masks = [m["full_mask"] for m in models]
                masks[first_model_index] = intersection
                branches.append({
                    "batches": list(option),
                    "then": make_leaf(masks),
                })
            return {"ask": model["rows"][second_row]["id"], "branches": branches}

        other_index = selected
        other_model = models[other_index]
        best_gain = -1
        best_row = None
        for gain, row_index in best_single[other_index]:
            if gain > best_gain:
                best_gain = gain
                best_row = row_index

        branches = []
        for option, other_mask in other_model["row_answers"][best_row]:
            masks = [m["full_mask"] for m in models]
            masks[first_model_index] = answer_mask
            masks[other_index] = other_mask
            branches.append({
                "batches": list(option),
                "then": make_leaf(masks),
            })
        return {
            "ask": other_model["rows"][best_row]["id"],
            "branches": branches,
        }

    if best_first is None:
        plan = make_leaf([model["full_mask"] for model in models])
    else:
        first_model_index, first_row = best_first
        first_model = models[first_model_index]
        branches = []
        for option, answer_mask in first_model["row_answers"][first_row]:
            branches.append({
                "batches": list(option),
                "then": build_second_question(first_model_index, answer_mask, first_row),
            })
        plan = {
            "ask": first_model["rows"][first_row]["id"],
            "branches": branches,
        }

    return {"net": nets, "closing": closing, "plan": plan}
