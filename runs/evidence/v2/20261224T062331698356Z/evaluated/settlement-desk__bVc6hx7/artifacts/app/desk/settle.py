"""Reconstruct the closed books and produce a two-lookup contingency plan.

Public entry point::

    settle(files) -> dict

``files`` maps a CSV basename (for example ``"bank.csv"``) to its text.  The
return value is the closing workpapers plus an adaptive bank-query plan::

    {"net": ..., "closing": ..., "unqueried": ..., "options": ..., "plan": ...}

Everything is integer cents, and every figure comes from the *effective*
exports as of ``cutoff``.  No I/O, clocks or randomness are used.
"""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

_SIGNS = {
    "sale": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
    "release": 1,
}

_EVENT_FILES = ("transactions", "refunds", "reserves")

_EMPTY = frozenset()


# ---------------------------------------------------------------------------
# CSV helpers
# ---------------------------------------------------------------------------

def _csv_rows(files, name):
    """Rows of ``<name>.csv`` as dicts of stripped text, keyed by header name."""
    target = name + ".csv"
    text = None
    if files is not None:
        getter = getattr(files, "get", None)
        if getter is not None:
            try:
                text = getter(target)
            except TypeError:
                text = None
        if text is None:
            items = getattr(files, "items", None)
            if items is not None:
                for key, value in items():
                    base = str(key).replace("\\", "/").rsplit("/", 1)[-1]
                    if base == target:
                        text = value
                        break
    if text is None:
        return []
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        return []

    rows = []
    header = None
    try:
        for raw in csv.reader(io.StringIO(text, newline="")):
            if header is None:
                header = [str(col).strip() for col in raw]
                if not header or all(not col for col in header):
                    header = None
                continue
            if not raw or all(not str(cell).strip() for cell in raw):
                continue
            row = {}
            for idx, col in enumerate(header):
                row[col] = str(raw[idx]).strip() if idx < len(raw) else ""
            rows.append(row)
    except csv.Error:  # pragma: no cover - defensive
        return rows
    return rows


def _parse_day(text):
    if not text:
        return None
    try:
        return date.fromisoformat(str(text).strip())
    except (TypeError, ValueError):
        return None


def _parse_int(text, default=0):
    if text is None:
        return default
    text = str(text).strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return int(float(text))
    except ValueError:
        return default


def _split_ids(text):
    if not text:
        return []
    return [part.strip() for part in str(text).split("|") if part.strip()]


# ---------------------------------------------------------------------------
# calendar
# ---------------------------------------------------------------------------

def _second_business_day(start, holidays):
    """Second business day strictly after ``start`` (weekends and holidays out)."""
    cur = start
    seen = 0
    while seen < 2:
        cur += timedelta(days=1)
        if cur.weekday() < 5 and cur not in holidays:
            seen += 1
    return cur


# ---------------------------------------------------------------------------
# pool model
# ---------------------------------------------------------------------------

class _Pool(object):
    """One independent pool of deposits and their feasible batch sets."""

    def __init__(self, name, row_ids, row_cents, row_opts, opt_merchants):
        self.name = name
        self.row_ids = list(row_ids)
        self.row_cents = list(row_cents)
        self.row_opts = [list(opts) for opts in row_opts]
        self.opt_merchants = [list(ms) for ms in opt_merchants]

        merchants = set()
        for ms in self.opt_merchants:
            merchants.update(m for m in ms if m is not None)
        self.merchants = sorted(merchants)

        self.initial = tuple(-1 for _ in self.row_ids)
        self.asms = self._enumerate()
        self.asm_credit = []
        for asm in self.asms:
            credit = {}
            for j, oi in enumerate(asm):
                merch = self.opt_merchants[j][oi]
                if merch is None:
                    continue
                credit[merch] = credit.get(merch, 0) + self.row_cents[j]
            self.asm_credit.append(credit)

        # (row, option) -> assignments using it, for fast consistency checks
        index = {}
        for a_idx, asm in enumerate(self.asms):
            for j, oi in enumerate(asm):
                index.setdefault((j, oi), set()).add(a_idx)
        self._index = dict((key, frozenset(val)) for key, val in index.items())

        self._all = frozenset(range(len(self.asms)))
        self._cons_cache = {}
        self._score_cache = {}
        self._answers_cache = {}
        self._one_cache = {}
        self._zero_vec = dict.fromkeys(self.merchants, 0)

    # -- enumeration -------------------------------------------------------
    def _enumerate(self):
        """All complete assignments, most-constrained row first."""
        rows = self.row_opts
        order = sorted(range(len(rows)), key=lambda j: (len(rows[j]), j))
        out = []

        def rec(pos, used, cur):
            if pos == len(order):
                out.append(tuple(cur))
                return
            j = order[pos]
            for oi, opt in enumerate(rows[j]):
                clash = False
                for bid in opt:
                    if bid in used:
                        clash = True
                        break
                if clash:
                    continue
                for bid in opt:
                    used.add(bid)
                cur[j] = oi
                rec(pos + 1, used, cur)
                cur[j] = 0
                for bid in opt:
                    used.discard(bid)

        rec(0, set(), [0] * len(rows))
        return out

    # -- state queries -----------------------------------------------------
    def consistent(self, state):
        """Indices of assignments compatible with a committed state."""
        hit = self._cons_cache.get(state)
        if hit is not None:
            return hit
        current = self._all
        for j, val in enumerate(state):
            if val < 0:
                continue
            options = self._index.get((j, val))
            if options is None:
                current = _EMPTY
                break
            if current is self._all:
                current = options
            else:
                current = current & options
            if not current:
                break
        self._cons_cache[state] = current
        return current

    def score(self, state):
        """``(per-merchant guaranteed credit, its total)`` for this pool."""
        hit = self._score_cache.get(state)
        if hit is not None:
            return hit
        cons = self.consistent(state)
        if not cons:
            result = (dict(self._zero_vec), 0)
            self._score_cache[state] = result
            return result
        credit = self.asm_credit
        ordered = sorted(cons)
        vec = {}
        total = 0
        for merch in self.merchants:
            best = None
            for idx in ordered:
                amt = credit[idx].get(merch, 0)
                if best is None or amt < best:
                    best = amt
                    if best == 0:
                        break
            if best is None:
                best = 0
            vec[merch] = best
            total += best
        result = (vec, total)
        self._score_cache[state] = result
        return result

    def answers(self, state):
        """Ambiguous rows: list of ``(row_index, sorted option indices)``."""
        hit = self._answers_cache.get(state)
        if hit is not None:
            return hit
        cons = self.consistent(state)
        out = []
        if cons:
            ordered = sorted(cons)
            for j in range(len(self.row_ids)):
                if state[j] >= 0:
                    continue
                seen = set()
                for idx in ordered:
                    seen.add(self.asms[idx][j])
                if len(seen) >= 2:
                    out.append((j, sorted(seen)))
        self._answers_cache[state] = out
        return out

    def option_sets(self, j):
        seen = []
        known = set()
        for asm in self.asms:
            oi = asm[j]
            if oi in known:
                continue
            known.add(oi)
            seen.append(list(self.row_opts[j][oi]))
        return seen

    def one_lookup(self, state):
        """Best total and choice for at most one more lookup in this pool."""
        hit = self._one_cache.get(state)
        if hit is not None:
            return hit
        base = self.score(state)[1]
        best = base
        choice = None
        for j, opts in self.answers(state):
            worst = None
            for oi in opts:
                total = self.score(self.commit(state, j, oi))[1]
                if worst is None or total < worst:
                    worst = total
            if worst is not None and worst > best:
                best = worst
                choice = (j, opts)
        result = (best, choice)
        self._one_cache[state] = result
        return result

    @staticmethod
    def commit(state, j, oi):
        return state[:j] + (oi,) + state[j + 1:]


# ---------------------------------------------------------------------------
# book reconstruction
# ---------------------------------------------------------------------------

def _read_cutoff(files):
    for row in _csv_rows(files, "close"):
        day = _parse_day(row.get("cutoff", ""))
        if day is not None:
            return day
    return None


def _read_holidays(files):
    out = set()
    for row in _csv_rows(files, "holidays"):
        day = _parse_day(row.get("date", ""))
        if day is not None:
            out.add(day)
    return out


def _read_merchants(files):
    opening = {}
    order = []
    for row in _csv_rows(files, "merchants"):
        name = row.get("merchant", "")
        if not name:
            continue
        if name not in opening:
            order.append(name)
        opening[name] = _parse_int(row.get("opening", ""), 0)
    return opening, order


def _read_batches(files, cutoff):
    batches = {}
    for row in _csv_rows(files, "batches"):
        bid = row.get("id", "")
        if not bid or bid in batches:
            continue
        day = _parse_day(row.get("date", ""))
        if day is None or day > cutoff:
            continue
        batches[bid] = {
            "pool": row.get("pool", ""),
            "merchant": row.get("merchant", ""),
            "date": day,
            "net": 0,
        }
    return batches


def _effective_events(files, cutoff, batches):
    """Winning revisions (highest received-by-cutoff revision), fully filtered."""
    best = {}
    for fname in _EVENT_FILES:
        for row in _csv_rows(files, fname):
            eid = row.get("id", "")
            if not eid:
                continue
            received = _parse_day(row.get("received", ""))
            if received is None or received > cutoff:
                continue
            rev = _parse_int(row.get("revision", ""), -1)
            cur = best.get(eid)
            if cur is None or rev > cur[0]:
                best[eid] = (rev, row)

    events = []
    for eid in sorted(best):
        _rev, row = best[eid]
        if row.get("status", "").strip().lower() != "posted":
            continue
        when = _parse_day(row.get("date", ""))
        if when is None or when > cutoff:
            continue
        if row.get("batch", "") not in batches:
            continue
        if row.get("kind", "").strip().lower() not in _SIGNS:
            continue
        events.append(row)
    return events


def _read_bank(files, cutoff):
    out = []
    seen = set()
    for row in _csv_rows(files, "bank"):
        bank_id = row.get("id", "")
        if not bank_id or bank_id in seen:
            continue
        day = _parse_day(row.get("date", ""))
        if day is None or day > cutoff:
            continue
        seen.add(bank_id)
        out.append({
            "id": bank_id,
            "pool": row.get("pool", ""),
            "date": day,
            "cents": _parse_int(row.get("cents", ""), 0),
            "eligible": set(_split_ids(row.get("eligible", ""))),
            "memo": _split_ids(row.get("memo", "")),
        })
    return out


def _deposit_options(dep, pool_ids, batches, holidays):
    """Feasible batch sets (one or two batches, one merchant) for a deposit."""
    cents = dep["cents"]
    eligible_set = dep["eligible"]
    eligible = []
    for bid in pool_ids:
        b = batches[bid]
        if bid not in eligible_set:
            continue
        if dep["date"] < b["date"]:
            continue
        if dep["date"] > _second_business_day(b["date"], holidays):
            continue
        eligible.append(bid)
    eligible.sort()

    found = []
    count = len(eligible)
    for i in range(count):
        b1 = eligible[i]
        info1 = batches[b1]
        m1 = info1["merchant"]
        n1 = info1["net"]
        if n1 == cents:
            found.append((b1,))
        for k in range(i + 1, count):
            b2 = eligible[k]
            info2 = batches[b2]
            if info2["merchant"] != m1:
                continue
            if n1 + info2["net"] == cents:
                found.append((b1, b2))
    found = sorted(set(found))

    memo = dep["memo"]
    if memo:
        memo_set = tuple(sorted(set(memo)))
        if 1 <= len(memo_set) <= 2 and memo_set in found:
            found = [memo_set]
        else:
            found = []
    return found


# ---------------------------------------------------------------------------
# plan construction
# ---------------------------------------------------------------------------

def _pay(joint, pools, merchants):
    """Per-merchant safe maxima for a joint state (keys = all merchants)."""
    totals = {}
    for p, pool in enumerate(pools):
        vec = pool.score(joint[p])[0]
        for merch, amt in vec.items():
            totals[merch] = totals.get(merch, 0) + amt
    return dict((merch, totals.get(merch, 0)) for merch in merchants)


def _second_node(joint, pools, merchants, first_p, first_state, gains):
    """Node for the final (second) lookup, or a payment leaf."""
    gains = list(gains)
    pool_first = pools[first_p]
    gains[first_p] = (pool_first.one_lookup(first_state)[0]
                      - pool_first.score(first_state)[1])

    q = None
    best_gain = 0
    for i, gain in enumerate(gains):
        if gain > best_gain:
            best_gain = gain
            q = i
    if q is None:
        return {"pay": _pay(joint, pools, merchants)}

    pool = pools[q]
    _value, choice = pool.one_lookup(joint[q])
    if choice is None:  # pragma: no cover - defensive
        return {"pay": _pay(joint, pools, merchants)}
    j, opts = choice
    branches = []
    for oi in opts:
        child = joint[:q] + (pool.commit(joint[q], j, oi),) + joint[q + 1:]
        branches.append({
            "batches": list(pool.row_opts[j][oi]),
            "then": {"pay": _pay(child, pools, merchants)},
        })
    return {"ask": pool.row_ids[j], "branches": branches}


def _build_plan(joint, pools, merchants):
    """Optimal adaptive plan using at most two bank lookups."""
    if not pools:
        return {"pay": _pay(joint, pools, merchants)}

    base = [pool.score(joint[i])[1] for i, pool in enumerate(pools)]
    base_total = sum(base)
    one = [pool.one_lookup(joint[i]) for i, pool in enumerate(pools)]
    gains = [one[i][0] - base[i] for i in range(len(pools))]

    best_value = base_total
    best_choice = None
    for p, pool in enumerate(pools):
        rest = base_total - base[p]
        other_gain = 0
        for i, gain in enumerate(gains):
            if i != p and gain > other_gain:
                other_gain = gain
        rows = pool.answers(joint[p])
        if not rows:
            continue
        state0 = joint[p]
        for j, opts in rows:
            worst = None
            for oi in opts:
                state1 = pool.commit(state0, j, oi)
                total1 = pool.score(state1)[1]
                here = pool.one_lookup(state1)[0] - total1
                gain = other_gain if other_gain > here else here
                value = rest + total1 + gain
                if worst is None or value < worst:
                    worst = value
            if worst is not None and worst > best_value:
                best_value = worst
                best_choice = (p, j, opts)

    if best_choice is None:
        return {"pay": _pay(joint, pools, merchants)}

    p, j, opts = best_choice
    pool = pools[p]
    branches = []
    for oi in opts:
        state1 = pool.commit(joint[p], j, oi)
        child = joint[:p] + (state1,) + joint[p + 1:]
        branches.append({
            "batches": list(pool.row_opts[j][oi]),
            "then": _second_node(child, pools, merchants, p, state1, gains),
        })
    return {"ask": pool.row_ids[j], "branches": branches}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def settle(files):
    """Reconstruct the book and return workpapers plus the contingency plan."""
    cutoff = _read_cutoff(files)
    if cutoff is None:
        cutoff = date.max
    holidays = _read_holidays(files)
    opening, order = _read_merchants(files)

    batches = _read_batches(files, cutoff)
    bank = _read_bank(files, cutoff)

    # -- effective events: batch nets and closing reserves ------------------
    closing = dict(opening)
    for b in batches.values():
        if b["merchant"] not in closing:
            closing[b["merchant"]] = 0

    for row in _effective_events(files, cutoff, batches):
        b = batches[row["batch"]]
        kind = row.get("kind", "").strip().lower()
        cents = _parse_int(row.get("cents", ""), 0)
        b["net"] += _SIGNS[kind] * cents
        merch = b["merchant"]
        if kind == "hold":
            closing[merch] = closing.get(merch, 0) + cents
        elif kind == "release":
            closing[merch] = closing.get(merch, 0) - cents

    # -- candidate batch sets for each included deposit ---------------------
    pool_ids = {}
    for bid in batches:
        pool_ids.setdefault(batches[bid]["pool"], []).append(bid)
    for ids in pool_ids.values():
        ids.sort()

    rows_by_pool = {}
    dep_options = {}
    for dep in bank:
        opts = _deposit_options(dep, pool_ids.get(dep["pool"], ()), batches,
                                holidays)
        dep_options[dep["id"]] = opts
        rows_by_pool.setdefault(dep["pool"], []).append(dep)

    pools = []
    for pool_name in sorted(rows_by_pool):
        deps = sorted(rows_by_pool[pool_name], key=lambda d: d["id"])
        pools.append(_Pool(
            pool_name,
            [dep["id"] for dep in deps],
            [dep["cents"] for dep in deps],
            [dep_options[dep["id"]] for dep in deps],
            [[batches[opt[0]]["merchant"] for opt in dep_options[dep["id"]]]
             for dep in deps],
        ))

    # -- merchant universe --------------------------------------------------
    merchants = list(order)
    known = set(merchants)
    for name in sorted(opening):
        if name not in known:
            known.add(name)
            merchants.append(name)

    joint = tuple(pool.initial for pool in pools)

    net = {}
    for bid in sorted(batches):
        net[bid] = batches[bid]["net"]

    closing_out = {}
    for name in merchants:
        closing_out[name] = closing.get(name, 0)

    unqueried = _pay(joint, pools, merchants)

    options_out = {}
    for pool in pools:
        for j, rid in enumerate(pool.row_ids):
            options_out[rid] = pool.option_sets(j)

    plan = _build_plan(joint, pools, merchants)

    return {
        "net": net,
        "closing": closing_out,
        "unqueried": unqueried,
        "options": options_out,
        "plan": plan,
    }
