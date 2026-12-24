"""Reconstruct the settlement books from raw exports as of cutoff."""

from datetime import date, timedelta

from .csvio import read_table

EVENT_FILES = ("transactions", "refunds", "reserves")


def _iso(text):
    return date.fromisoformat(text)


class Book(object):
    """Parsed book as of cutoff."""

    __slots__ = (
        "cutoff",
        "holidays",
        "openings",
        "merchants",
        "batches",
        "nets",
        "closing",
        "bank_rows",
        "options",
        "candidates",
        "batch_merchant",
        "batch_pool",
        "batch_date",
        "window_ends",
        "pool_batches",
        "pool_rows",
    )


def _event_latest(files, stem, cutoff):
    """Return effective winning row per event id in one export file."""
    latest = {}
    for row in read_table(files, stem):
        received = row.get("received", "")
        if received:
            try:
                if _iso(received) > cutoff:
                    continue
            except ValueError:
                continue
        raw_rev = row.get("revision", "")
        try:
            rev = int(raw_rev)
        except (TypeError, ValueError):
            continue
        eid = row.get("id", "")
        if not eid:
            continue
        current = latest.get(eid)
        if current is None or rev > current[0]:
            latest[eid] = (rev, row)
    return latest


def load_book(files):
    book = Book()

    close_rows = read_table(files, "close")
    cutoff = None
    for candidate in close_rows:
        text = candidate.get("cutoff", "")
        if text:
            try:
                cutoff = _iso(text)
            except ValueError:
                cutoff = None
            if cutoff is not None:
                break
    if cutoff is None:
        # Defensive fallback: treat every dated row as visible.
        cutoff = date.max
    book.cutoff = cutoff

    holidays = set()
    for row in read_table(files, "holidays"):
        text = row.get("date", "")
        if text:
            holidays.add(_iso(text))
    book.holidays = holidays

    openings = {}
    for row in read_table(files, "merchants"):
        name = row.get("merchant", "")
        if not name:
            continue
        openings[name] = int(row.get("opening", "0") or "0")
    book.openings = openings

    # Included batches: contractual date through cutoff.
    batches = {}
    batch_merchant = {}
    batch_pool = {}
    batch_date = {}
    for row in read_table(files, "batches"):
        bid = row.get("id", "")
        if not bid:
            continue
        bdate = _iso(row["date"])
        if bdate > cutoff:
            continue
        batches[bid] = True
        batch_merchant[bid] = row.get("merchant", "")
        batch_pool[bid] = row.get("pool", "")
        batch_date[bid] = bdate
    book.batches = batches
    book.batch_merchant = batch_merchant
    book.batch_pool = batch_pool
    book.batch_date = batch_date

    merchants = set(openings)
    for bid in batches:
        merchants.add(batch_merchant[bid])
    book.merchants = sorted(merchants)

    nets = {bid: 0 for bid in batches}
    hold_by_merchant = {}
    release_by_merchant = {}

    for stem in EVENT_FILES:
        latest = _event_latest(files, stem, cutoff)
        for _eid, (_rev, row) in latest.items():
            status = (row.get("status", "") or "").strip()
            if status != "posted":
                # A latest void cancels the event; no fallback to older revisions.
                continue
            raw_date = row.get("date", "")
            try:
                edate = _iso(raw_date)
            except (TypeError, ValueError):
                continue
            if edate > cutoff:
                continue
            bid = row.get("batch", "")
            if bid not in batches:
                continue
            cents = int(row.get("cents", "0") or "0")
            kind = (row.get("kind", "") or "").strip()
            merchant = batch_merchant[bid]
            if kind == "sale":
                nets[bid] += cents
            elif kind in ("refund", "fee"):
                nets[bid] -= cents
            elif kind == "hold":
                nets[bid] -= cents
                hold_by_merchant[merchant] = hold_by_merchant.get(merchant, 0) + cents
            elif kind == "release":
                nets[bid] += cents
                release_by_merchant[merchant] = release_by_merchant.get(merchant, 0) + cents
            else:
                continue
    book.nets = nets

    closing = {}
    for merchant in book.merchants:
        closing[merchant] = (
            openings.get(merchant, 0)
            + hold_by_merchant.get(merchant, 0)
            - release_by_merchant.get(merchant, 0)
        )
    book.closing = closing

    # Bank rows.
    bank_rows = []
    for row in read_table(files, "bank"):
        rid = row.get("id", "")
        if not rid:
            continue
        try:
            dep_date = _iso(row["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if dep_date > cutoff:
            continue
        elig_raw = row.get("eligible", "") or ""
        eligible = []
        seen = set()
        for token in elig_raw.split("|"):
            token = token.strip()
            if token and token not in seen:
                seen.add(token)
                eligible.append(token)
        memo_raw = row.get("memo", "") or ""
        if memo_raw.strip() == "":
            memo = None
        else:
            memo_tokens = []
            for token in memo_raw.split("|"):
                token = token.strip()
                if token:
                    memo_tokens.append(token)
            memo = memo_tokens
        bank_rows.append(
            {
                "id": rid,
                "pool": row.get("pool", ""),
                "date": dep_date,
                "cents": int(row.get("cents", "0") or "0"),
                "eligible": eligible,
                "memo": memo,
            }
        )
    bank_rows.sort(key=lambda r: r["id"])
    book.bank_rows = bank_rows

    # Settlement windows and eligibility.
    window_ends = {}

    def window_end(bdate):
        cached = window_ends.get(bdate)
        if cached is not None:
            return cached
        cur = bdate
        counted = 0
        while counted < 2:
            cur += timedelta(days=1)
            if cur.weekday() < 5 and cur not in holidays:
                counted += 1
        window_ends[bdate] = cur
        return cur

    book.window_ends = window_ends

    candidates = {}
    options = {}
    for row in bank_rows:
        rid = row["id"]
        pool = row["pool"]
        cents = row["cents"]
        dep_date = row["date"]
        eligible_batches = []
        seen_batches = set()
        for bid in row["eligible"]:
            if bid in seen_batches or bid not in batches:
                continue
            seen_batches.add(bid)
            if batch_pool[bid] != pool:
                continue
            bdate = batch_date[bid]
            if bdate <= dep_date <= window_end(bdate):
                eligible_batches.append(bid)

        eligible_set = set(eligible_batches)
        cands = []
        if row["memo"] is not None:
            memo = row["memo"]
            if 1 <= len(memo) <= 2 and len(set(memo)) == len(memo):
                if all(m in eligible_set for m in memo):
                    merchant = batch_merchant[memo[0]]
                    if all(batch_merchant[m] == merchant for m in memo) and sum(
                        nets[m] for m in memo
                    ) == cents:
                        cands = [tuple(sorted(memo))]
        else:
            # Group eligible batches by merchant and net amount so that one-
            # and two-batch explanations are found without a quadratic scan.
            by_merchant = {}
            for bid in eligible_batches:
                merchant = batch_merchant[bid]
                bucket = by_merchant.get(merchant)
                if bucket is None:
                    bucket = {}
                    by_merchant[merchant] = bucket
                bucket.setdefault(nets[bid], []).append(bid)
            found = set()
            for bucket in by_merchant.values():
                singles = bucket.get(cents)
                if singles:
                    for bid in singles:
                        found.add((bid,))
                for amount, group in bucket.items():
                    other = bucket.get(cents - amount)
                    if not other:
                        continue
                    for a in group:
                        for b in other:
                            if a < b:
                                found.add((a, b))
            cands = sorted(found)
        candidates[rid] = list(cands)
        options[rid] = [list(c) for c in cands]

    book.candidates = candidates
    book.options = options

    # Group batches and rows by pool.
    pool_batches = {}
    for bid in batches:
        pool_batches.setdefault(batch_pool[bid], []).append(bid)
    for pool in pool_batches:
        pool_batches[pool].sort()
    pool_rows = {}
    for row in bank_rows:
        pool_rows.setdefault(row["pool"], []).append(row["id"])
    for pool in pool_rows:
        pool_rows[pool].sort()
    book.pool_batches = pool_batches
    book.pool_rows = pool_rows
    return book
