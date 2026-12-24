"""Local feasible assignments for one pool.

A pool's evidence is tiny (at most 8 batches and 5 bank rows), so every
feasible assignment can be enumerated by depth-first search over the deposits
while tracking which batch bits are already claimed.
"""

from .books import completeness


def _alone_mask(deposit, batches, net):
    """Batches that could explain the deposit on their own, as bit values."""
    out = []
    for batch in batches:
        if completeness(deposit, batch, net):
            out.append(1 << batch["index"])
    return out


def _pair_masks(deposit, batches, net):
    """Batch pairs (same merchant, both eligible for the row) summing to it."""
    memo = deposit["memo"]
    if memo is not None:
        if len(memo) != 2:
            return []
        wanted = set(memo)
        by_id = {b["id"]: b for b in batches}
        chosen = [by_id[w] for w in sorted(wanted) if w in by_id]
        if len(chosen) != 2:
            return []
        first, second = chosen
        if first["pool"] != deposit["pool"] or second["pool"] != deposit["pool"]:
            return []
        if first["id"] not in deposit["eligible"] or second["id"] not in deposit["eligible"]:
            return []
        for batch in (first, second):
            if not (batch["date"] <= deposit["date"] <= batch["window_end"]):
                return []
        if first["merchant"] != second["merchant"]:
            return []
        if net[first["id"]] + net[second["id"]] != deposit["cents"]:
            return []
        return [(1 << first["index"]) | (1 << second["index"])]

    eligible = set(deposit["eligible"])
    usable = [
        b
        for b in batches
        if b["pool"] == deposit["pool"]
        and b["id"] in eligible
        and b["date"] <= deposit["date"] <= b["window_end"]
    ]
    out = []
    for i in range(len(usable)):
        for j in range(i + 1, len(usable)):
            first, second = usable[i], usable[j]
            if first["merchant"] != second["merchant"]:
                continue
            if net[first["id"]] + net[second["id"]] != deposit["cents"]:
                continue
            out.append((1 << first["index"]) | (1 << second["index"]))
    return out


def option_masks(deposit, batches, net):
    """Sorted distinct batch-set masks that could explain one deposit."""
    masks = set(_alone_mask(deposit, batches, net))
    masks.update(_pair_masks(deposit, batches, net))
    return sorted(masks)


def enumerate_pool(deposit_rows, batches, net):
    """Enumerate every feasible assignment of one pool.

    Returns ``(assignments, answers)`` where an assignment is a tuple with one
    chosen option index per deposit (deposits in ``deposit_rows`` order) and
    ``answers[deposit_id]`` is the list of option masks that appear in at least
    one feasible assignment (canonical order).
    """
    simple = []
    for row in deposit_rows:
        masks = option_masks(row, batches, net)
        if not masks:
            return [], {}
        simple.append((row["id"], row["cents"], masks))

    # Search deposits with the fewest options first to prune early.
    order = sorted(range(len(simple)), key=lambda i: (len(simple[i][2]), simple[i][0]))
    position_of = {deposit_index: pos for pos, deposit_index in enumerate(order)}
    masks_by_position = [simple[i][2] for i in order]

    # Candidate batch bit -> positions that can use it (for nothing fancy, the
    # plain disjointness check on the used-bit mask is enough).
    chosen = [0] * len(simple)
    found = []

    def search(pos, used):
        if pos == len(order):
            found.append(tuple(chosen))
            return
        for option, mask in enumerate(masks_by_position[pos]):
            if mask & used:
                continue
            chosen[order[pos]] = option
            search(pos + 1, used | mask)

    search(0, 0)

    if not found:
        return [], {}

    # Distinct feasible answers per deposit, in canonical (sorted mask) order.
    answers = {}
    remap = []
    for deposit_index, (deposit_id, _cents, masks) in enumerate(simple):
        used_options = sorted({assignment[deposit_index] for assignment in found})
        answers[deposit_id] = [masks[option] for option in used_options]
        remap.append({option: position for position, option in enumerate(used_options)})

    # Re-express the assignments with indices into the answer lists.
    canonical = [
        tuple(remap[index][option] for index, option in enumerate(assignment))
        for assignment in found
    ]
    return canonical, answers
