"""Reconstruct nets, closing reserves, and candidate allocations."""

from .parse import SIGNED_KINDS, add_business_days


def eligible_batches(row, batches, holidays):
    unseen = set()
    eligible = []
    for bid in row["eligible"]:
        if bid in unseen:
            continue
        unseen.add(bid)
        batch = batches.get(bid)
        if batch is None:
            continue
        if batch["pool"] != row["pool"]:
            continue
        if batch["date"] > row["date"]:
            continue
        limit = add_business_days(batch["date"], 2, holidays)
        if row["date"] > limit:
            continue
        eligible.append(bid)
    return eligible


def allocation_options(row, eligible, batches, net):
    cents = row["cents"]
    if row["memo"]:
        memo = row["memo"]
        unique = frozenset(memo)
        if len(memo) != len(unique) or not 1 <= len(unique) <= 2:
            return []
        eligible_set = set(eligible)
        merchant = None
        total = 0
        for bid in unique:
            if bid not in eligible_set:
                return []
            batch = batches[bid]
            if merchant is None:
                merchant = batch["merchant"]
            elif batch["merchant"] != merchant:
                return []
            total += net[bid]
        if total != cents:
            return []
        return [tuple(sorted(unique))]

    found = set()
    for i, a in enumerate(eligible):
        if net[a] == cents:
            found.add((a,))
        for b in eligible[i + 1:]:
            if batches[a]["merchant"] != batches[b]["merchant"]:
                continue
            if net[a] + net[b] == cents:
                found.add(tuple(sorted((a, b))))
    return sorted(found)


def build_books(cutoff, holidays, opening, batches, events, bank):
    merchants = sorted(opening)
    known = set(merchants)

    net = {bid: 0 for bid in batches}
    closing = {m: opening[m] for m in merchants}

    for ev in events:
        batch = batches[ev["batch"]]
        merchant = batch["merchant"]
        if merchant not in known:
            known.add(merchant)
            merchants.append(merchant)
            closing[merchant] = 0
        amount = ev["cents"]
        sign = SIGNED_KINDS.get(ev["kind"], 0)
        if sign == 1:
            net[ev["batch"]] += amount
        elif sign == -1:
            net[ev["batch"]] -= amount
        if ev["kind"] == "hold":
            closing[merchant] += amount
        elif ev["kind"] == "release":
            closing[merchant] -= amount

    merchants.sort()

    options_by_row = {}
    for row in bank:
        eligible = eligible_batches(row, batches, holidays)
        options_by_row[row["id"]] = allocation_options(row, eligible, batches, net)

    return merchants, net, closing, options_by_row
