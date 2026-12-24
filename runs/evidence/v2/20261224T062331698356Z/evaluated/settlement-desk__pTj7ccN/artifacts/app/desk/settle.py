"""Reconstruct a settlement book from raw exports and build a safe closing plan.

The public entry point is :func:`settle`.  It consumes a mapping of CSV file
basenames to text and returns the workpapers and settlement plan as plain
JSON-compatible Python data.
"""

from __future__ import annotations

import csv
import io
import itertools
from collections import defaultdict
from datetime import date, timedelta


# ---------------------------------------------------------------------------
# CSV input helpers
# ---------------------------------------------------------------------------

def _read_rows(files, name):
    """Read *name* from *files* as a list of dictionaries with stripped keys."""
    text = None
    if files is not None:
        text = files.get(name)
        if text is None:
            for key in files:
                if isinstance(key, str) and key.lower() == name.lower():
                    text = files[key]
                    break
    if text is None:
        return []
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    if text.startswith("\ufeff"):
        text = text[1:]
    stream = io.StringIO(text, newline="")
    reader = csv.DictReader(stream)
    if reader.fieldnames is None:
        return []
    fieldmap = {}
    for field in reader.fieldnames:
        if field is None:
            continue
        clean = field.strip()
        if clean.startswith("\ufeff"):
            clean = clean[1:]
        fieldmap[field] = clean
    rows = []
    for raw in reader:
        row = {}
        for key, value in raw.items():
            if key is None:
                continue
            clean = fieldmap.get(key, key.strip())
            if isinstance(value, str):
                value = value.strip()
            row[clean] = value
        if not row:
            continue
        if all(value is None or value == "" for value in row.values()):
            continue
        rows.append(row)
    return rows


def _as_date(value):
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    return date.fromisoformat(value)


def _as_int(value):
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    value = str(value).strip()
    if not value:
        return 0
    return int(value)


def _split_ids(value):
    if value is None:
        return []
    out = []
    seen = set()
    for piece in value.split("|"):
        piece = piece.strip()
        if piece and piece not in seen:
            seen.add(piece)
            out.append(piece)
    return out


# ---------------------------------------------------------------------------
# Book reconstruction
# ---------------------------------------------------------------------------

def _reconstruct(files):
    close_rows = _read_rows(files, "close.csv")
    cutoff = _as_date(close_rows[0].get("cutoff")) if close_rows else None
    if cutoff is None:
        cutoff = date.max

    openings = {}
    for row in _read_rows(files, "merchants.csv"):
        merchant = row.get("merchant", "")
        if merchant:
            openings[merchant] = _as_int(row.get("opening"))

    holidays = set()
    for row in _read_rows(files, "holidays.csv"):
        value = _as_date(row.get("date"))
        if value is not None:
            holidays.add(value)

    batches = {}
    for row in _read_rows(files, "batches.csv"):
        bid = row.get("id", "")
        if not bid:
            continue
        info = (
            row.get("pool", ""),
            row.get("merchant", ""),
            _as_date(row.get("date")),
        )
        if bid not in batches:
            batches[bid] = info

    included = {
        bid: info
        for bid, info in batches.items()
        if info[2] is not None and info[2] <= cutoff
    }
    pool_of = {bid: info[0] for bid, info in included.items()}
    merchant_of = {bid: info[1] for bid, info in included.items()}
    batch_date = {bid: info[2] for bid, info in included.items()}

    # Effective event rows: highest revision received by cutoff, then the
    # date/batch cutoffs apply to that winning revision only.
    event_rows = defaultdict(list)
    for filename in ("transactions.csv", "refunds.csv", "reserves.csv"):
        for row in _read_rows(files, filename):
            eid = row.get("id", "")
            if eid:
                event_rows[eid].append(row)

    signs = {
        "sale": 1,
        "refund": -1,
        "fee": -1,
        "hold": -1,
        "release": 1,
    }
    net = {bid: 0 for bid in included}
    hold_effect = defaultdict(int)

    for rows in event_rows.values():
        visible = []
        for row in rows:
            received = _as_date(row.get("received"))
            if received is None or received > cutoff:
                continue
            try:
                revision = int((row.get("revision") or "").strip())
            except ValueError:
                continue
            visible.append((revision, row))
        if not visible:
            continue
        top = max(revision for revision, _ in visible)
        winner = None
        for revision, row in visible:
            if revision == top:
                winner = row
                break
        if winner is None:
            continue
        if (winner.get("status") or "").strip() != "posted":
            continue
        bid = winner.get("batch", "")
        if bid not in included:
            continue
        event_date = _as_date(winner.get("date"))
        if event_date is None or event_date > cutoff:
            continue
        kind = (winner.get("kind") or "").strip()
        amount = _as_int(winner.get("cents"))
        sign = signs.get(kind)
        if sign is not None:
            net[bid] += sign * amount
        merchant = merchant_of.get(bid)
        if merchant is not None:
            if kind == "hold":
                hold_effect[merchant] += amount
            elif kind == "release":
                hold_effect[merchant] -= amount

    merchants = set(openings) | set(merchant_of.values())
    closing = {
        merchant: openings.get(merchant, 0) + hold_effect.get(merchant, 0)
        for merchant in merchants
    }

    # Bank deposits through cutoff.
    bank_rows = []
    seen_bank = set()
    for row in _read_rows(files, "bank.csv"):
        bid = row.get("id", "")
        if not bid or bid in seen_bank:
            continue
        deposit_date = _as_date(row.get("date"))
        if deposit_date is None or deposit_date > cutoff:
            continue
        seen_bank.add(bid)
        memo_raw = row.get("memo") or ""
        if not isinstance(memo_raw, str):
            memo_raw = str(memo_raw)
        memo_raw = memo_raw.strip()
        if memo_raw:
            memo = tuple(
                sorted({piece.strip() for piece in memo_raw.split("|") if piece.strip()})
            )
        else:
            memo = None
        bank_rows.append(
            {
                "id": bid,
                "pool": row.get("pool", ""),
                "date": deposit_date,
                "cents": _as_int(row.get("cents")),
                "eligible": _split_ids(row.get("eligible")),
                "memo": memo,
            }
        )

    return {
        "cutoff": cutoff,
        "openings": openings,
        "holidays": holidays,
        "included": included,
        "pool_of": pool_of,
        "merchant_of": merchant_of,
        "batch_date": batch_date,
        "net": net,
        "closing": closing,
        "merchants": merchants,
        "bank_rows": bank_rows,
    }


# ---------------------------------------------------------------------------
# Local pool model: feasible assignments and evidence partitions
# ---------------------------------------------------------------------------

class _Pool:
    def __init__(self, name, batches, rows, merchant_of, net, batch_date, holidays):
        self.name = name
        self.batches = list(batches)
        self.rows = list(rows)
        self.row_count = len(self.rows)
        self.index = {bid: i for i, bid in enumerate(self.batches)}
        self.merchant_of = merchant_of
        self.net = net
        self.batch_date = batch_date
        self.holidays = holidays
        self._window_cache = {}
        self._build_candidates()
        self._build_assignments()
        self._vec_cache = {}
        self._gain_cache = {}

    # -- eligibility and candidate sets -----------------------------------

    def _second_business_day(self, bid):
        cached = self._window_cache.get(bid)
        if cached is not None:
            return cached
        current = self.batch_date[bid]
        counted = 0
        while counted < 2:
            current += timedelta(days=1)
            if current.weekday() < 5 and current not in self.holidays:
                counted += 1
        self._window_cache[bid] = current
        return current

    def _build_candidates(self):
        for row in self.rows:
            deposit_date = row["date"]
            eligible = []
            seen = set()
            for bid in row["eligible"]:
                if bid in seen:
                    continue
                seen.add(bid)
                if bid not in self.index:
                    continue
                if self.merchant_of is not None:
                    if self.merchant_of.get(bid) is None:
                        continue
                if self.batch_date[bid] <= deposit_date <= self._second_business_day(bid):
                    eligible.append(bid)
            eligible.sort()
            memo = row["memo"]
            candidates = []
            for size in (1, 2):
                if size > len(eligible):
                    continue
                for combo in itertools.combinations(eligible, size):
                    if memo is not None and tuple(sorted(combo)) != memo:
                        continue
                    merchants = {self.merchant_of[b] for b in combo}
                    if len(merchants) != 1:
                        continue
                    total = 0
                    for bid in combo:
                        total += self.net[bid]
                    if total != row["cents"]:
                        continue
                    candidates.append(tuple(sorted(combo)))
            row["candidates"] = sorted(set(candidates))

    # -- assignment enumeration ------------------------------------------

    def _build_assignments(self):
        if self.row_count == 0:
            self.assignments = [()]
            self.answer_sets = []
            self.credits = [{}]
            self.root = (0,)
            return

        masks = []
        for row in self.rows:
            row_masks = []
            for candidate in row["candidates"]:
                mask = 0
                for bid in candidate:
                    mask |= 1 << self.index[bid]
                row_masks.append(mask)
            masks.append(row_masks)

        order = sorted(
            range(self.row_count),
            key=lambda i: (len(self.rows[i]["candidates"]), i),
        )

        memo = {}

        def suffixes(position, used):
            key = (position, used)
            cached = memo.get(key)
            if cached is not None:
                return cached
            if position == self.row_count:
                result = ((),)
            else:
                i = order[position]
                found = []
                for candidate_index, mask in enumerate(masks[i]):
                    if used & mask:
                        continue
                    for tail in suffixes(position + 1, used | mask):
                        found.append((candidate_index,) + tail)
                result = tuple(found)
            memo[key] = result
            return result

        found = suffixes(0, 0)
        assignments = []
        seen_assignments = set()
        for suffix in found:
            per_row = [None] * self.row_count
            for position, row_index in enumerate(order):
                per_row[row_index] = suffix[position]
            assignment = tuple(per_row)
            if assignment not in seen_assignments:
                seen_assignments.add(assignment)
                assignments.append(assignment)
        assignments.sort()
        self.assignments = assignments
        self.root = tuple(range(len(assignments)))

        self.answer_sets = []
        for row_index, row in enumerate(self.rows):
            candidates = row["candidates"]
            if not assignments:
                self.answer_sets.append([])
                continue
            self.answer_sets.append(
                [candidates[assignment[row_index]] for assignment in assignments]
            )

        if not assignments:
            self.assignments = []
            self.root = ()
            self.credits = []
            return

        self.credits = []
        for assignment in assignments:
            credit = {}
            for row_index, candidate_index in enumerate(assignment):
                row = self.rows[row_index]
                candidate = row["candidates"][candidate_index]
                merchant = self.merchant_of[candidate[0]]
                credit[merchant] = credit.get(merchant, 0) + row["cents"]
            self.credits.append(credit)

    # -- state utilities --------------------------------------------------

    def state_vector(self, state):
        cached = self._vec_cache.get(state)
        if cached is not None:
            return cached
        merchants = set()
        for assignment_index in state:
            merchants.update(self.credits[assignment_index].keys())
        vector = {}
        for merchant in merchants:
            best = None
            for assignment_index in state:
                value = self.credits[assignment_index].get(merchant, 0)
                if best is None or value < best:
                    best = value
            vector[merchant] = best if best is not None else 0
        result = (vector, sum(vector.values()))
        self._vec_cache[state] = result
        return result

    def partition(self, state, row_index):
        groups = {}
        answers = self.answer_sets[row_index]
        if not answers:
            return groups
        for assignment_index in state:
            answer = answers[assignment_index]
            group = groups.get(answer)
            if group is None:
                groups[answer] = [assignment_index]
            else:
                group.append(assignment_index)
        return {answer: tuple(indices) for answer, indices in groups.items()}

    def best_gain(self, state):
        cached = self._gain_cache.get(state)
        if cached is not None:
            return cached
        _, base = self.state_vector(state)
        best = (0, -1, None)
        for row_index in range(self.row_count):
            groups = self.partition(state, row_index)
            if len(groups) <= 1:
                continue
            worst = None
            for group_state in groups.values():
                value = self.state_vector(group_state)[1]
                if worst is None or value < worst:
                    worst = value
            gain = worst - base
            if gain > best[0]:
                best = (gain, row_index, groups)
        self._gain_cache[state] = best
        return best


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def _build_plan(pools, root_vectors, root_values, base_vector, base_total, merchants):
    root_gains = []
    for pool in pools:
        root_gains.append(pool.best_gain(pool.root))

    def combined(overrides):
        vector = dict(base_vector)
        for pool_index, (state, pool_vector) in overrides.items():
            root_vector = root_vectors[pool_index]
            for merchant in set(root_vector) | set(pool_vector):
                vector[merchant] = (
                    vector.get(merchant, 0)
                    - root_vector.get(merchant, 0)
                    + pool_vector.get(merchant, 0)
                )
        return {merchant: int(vector.get(merchant, 0)) for merchant in merchants}

    best_total = base_total
    best_choice = None

    for pool_index, pool in enumerate(pools):
        other_gain = 0
        other_pool = -1
        for candidate_index, gain_info in enumerate(root_gains):
            if candidate_index != pool_index and gain_info[0] > other_gain:
                other_gain = gain_info[0]
                other_pool = candidate_index
        for row_index in range(pool.row_count):
            groups = pool.partition(pool.root, row_index)
            if len(groups) <= 1:
                continue
            worst = None
            for group_state in groups.values():
                group_vector, group_value = pool.state_vector(group_state)
                second_gain = pool.best_gain(group_state)[0]
                value = group_value + max(second_gain, other_gain)
                if worst is None or value < worst:
                    worst = value
            total = base_total - root_values[pool_index] + worst
            if total > best_total:
                best_total = total
                best_choice = (pool_index, row_index, other_gain, other_pool)

    if best_choice is None:
        return {"pay": combined({})}

    pool_index, row_index, other_gain, other_pool = best_choice
    pool = pools[pool_index]
    root_groups = pool.partition(pool.root, row_index)
    branches = []
    for answer in sorted(root_groups):
        group_state = root_groups[answer]
        group_vector, _ = pool.state_vector(group_state)
        second_gain, second_row, second_groups = pool.best_gain(group_state)

        if second_gain > 0 and second_gain >= other_gain:
            sub_branches = []
            for second_answer in sorted(second_groups):
                second_state = second_groups[second_answer]
                second_vector, _ = pool.state_vector(second_state)
                sub_branches.append(
                    {
                        "batches": list(second_answer),
                        "then": {
                            "pay": combined(
                                {pool_index: (second_state, second_vector)}
                            )
                        },
                    }
                )
            then = {"ask": pool.rows[second_row]["id"], "branches": sub_branches}
        elif other_gain > 0:
            other = pools[other_pool]
            _, other_row, other_groups = root_gains[other_pool]
            sub_branches = []
            for second_answer in sorted(other_groups):
                second_state = other_groups[second_answer]
                second_vector, _ = other.state_vector(second_state)
                sub_branches.append(
                    {
                        "batches": list(second_answer),
                        "then": {
                            "pay": combined(
                                {
                                    pool_index: (group_state, group_vector),
                                    other_pool: (second_state, second_vector),
                                }
                            )
                        },
                    }
                )
            then = {"ask": other.rows[other_row]["id"], "branches": sub_branches}
        else:
            then = {"pay": combined({pool_index: (group_state, group_vector)})}

        branches.append({"batches": list(answer), "then": then})

    return {"ask": pool.rows[row_index]["id"], "branches": branches}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def settle(files):
    """Return workpapers and an optimal two-lookup settlement plan."""
    book = _reconstruct(files)
    included = book["included"]
    merchant_of = book["merchant_of"]
    net = book["net"]
    batch_date = book["batch_date"]
    holidays = book["holidays"]

    batch_by_pool = defaultdict(list)
    for bid in included:
        batch_by_pool[book["pool_of"][bid]].append(bid)
    row_by_pool = defaultdict(list)
    for row in book["bank_rows"]:
        row_by_pool[row["pool"]].append(row)

    pools = []
    for pool_name in sorted(set(batch_by_pool) | set(row_by_pool)):
        batches = sorted(batch_by_pool.get(pool_name, []))
        rows = sorted(row_by_pool.get(pool_name, []), key=lambda item: item["id"])
        pools.append(
            _Pool(
                pool_name,
                batches,
                rows,
                merchant_of,
                net,
                batch_date,
                holidays,
            )
        )

    merchants = set(book["merchants"])
    root_vectors = []
    root_values = []
    base_vector = {}
    base_total = 0
    for pool in pools:
        vector, value = pool.state_vector(pool.root)
        root_vectors.append(vector)
        root_values.append(value)
        base_total += value
        for merchant, amount in vector.items():
            base_vector[merchant] = base_vector.get(merchant, 0) + amount

    unqueried = {
        merchant: int(base_vector.get(merchant, 0)) for merchant in merchants
    }

    options = {}
    for pool in pools:
        for row_index, row in enumerate(pool.rows):
            answers = set()
            for assignment_index in pool.root:
                answers.add(pool.answer_sets[row_index][assignment_index])
            if not answers:
                answers.update(row["candidates"])
            options[row["id"]] = [list(answer) for answer in sorted(answers)]

    plan = _build_plan(
        pools,
        root_vectors,
        root_values,
        base_vector,
        base_total,
        merchants,
    )

    return {
        "net": {bid: int(net[bid]) for bid in included},
        "closing": {merchant: int(book["closing"][merchant]) for merchant in merchants},
        "unqueried": unqueried,
        "options": options,
        "plan": plan,
    }
