"""Rebuild the contractual books from the raw exports at cutoff."""

from datetime import date, timedelta

from .parse import read_table, split_ids, to_int

EVENT_FILES = ("transactions", "refunds", "reserves")

# Sign applied to the positive magnitude on each event kind.
SIGNS = {
    "sale": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
    "release": 1,
}

POSTED = "posted"


def parse_date(text):
    if text is None:
        return None
    value = str(text).strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _table(files, name):
    for key in (name + ".csv", name):
        if key in files:
            return read_table(files.get(key))
    return []


def _cutoff(files):
    for row in _table(files, "close"):
        day = parse_date(row.get("cutoff"))
        if day is not None:
            return day
    return None


def _holidays(files):
    out = set()
    for row in _table(files, "holidays"):
        day = parse_date(row.get("date"))
        if day is not None:
            out.add(day)
    return out


def _merchants(files):
    order = []
    opening = {}
    for row in _table(files, "merchants"):
        merchant = (row.get("merchant") or "").strip()
        if not merchant:
            continue
        if merchant not in opening:
            order.append(merchant)
        opening[merchant] = to_int(row.get("opening"))
    return order, opening


def _batches(files, cutoff):
    order = []
    info = {}
    for row in _table(files, "batches"):
        bid = (row.get("id") or "").strip()
        if not bid or bid in info:
            continue
        day = parse_date(row.get("date"))
        if day is None or cutoff is None or day > cutoff:
            continue
        info[bid] = {
            "id": bid,
            "pool": (row.get("pool") or "").strip(),
            "merchant": (row.get("merchant") or "").strip(),
            "date": day,
        }
        order.append(bid)
    return order, info


def _row_key(row):
    """Deterministic tie-breaker so duplicate revisions resolve identically."""
    return tuple(sorted((str(k), str(v)) for k, v in row.items()))


def _effective_rows(files, cutoff):
    """Pick, per event id, the highest revision received by cutoff."""
    winners = {}
    for name in EVENT_FILES:
        for row in _table(files, name):
            event_id = (row.get("id") or "").strip()
            if not event_id:
                continue
            received = parse_date(row.get("received"))
            if received is not None and cutoff is not None and received > cutoff:
                continue
            key = (to_int(row.get("revision")), _row_key(row))
            current = winners.get(event_id)
            if current is None or key > current[0]:
                winners[event_id] = (key, row)
    return [row for _, row in winners.values()]


def _events(files, cutoff, batches):
    """Effective posted rows in scope, as (batch, kind, signed cents)."""
    out = []
    for row in _effective_rows(files, cutoff):
        if (row.get("status") or "").strip().lower() != POSTED:
            continue
        day = parse_date(row.get("date"))
        if day is None or cutoff is None or day > cutoff:
            continue
        bid = (row.get("batch") or "").strip()
        if bid not in batches:
            continue
        kind = (row.get("kind") or "").strip().lower()
        sign = SIGNS.get(kind)
        if sign is None:
            continue
        out.append((bid, kind, sign * abs(to_int(row.get("cents")))))
    return out


def window_end(start, holidays, count=2):
    """Second following business day (weekends and holidays excluded)."""
    current = start
    seen = 0
    while seen < count:
        current = current + timedelta(days=1)
        if current.weekday() < 5 and current not in holidays:
            seen += 1
    return current


def build_books(files):
    cutoff = _cutoff(files)
    holidays = _holidays(files)
    merchant_order, opening = _merchants(files)
    batch_order, batches = _batches(files, cutoff)

    net = dict.fromkeys(batch_order, 0)
    holds = {}
    releases = {}
    for bid, kind, amount in _events(files, cutoff, batches):
        net[bid] += amount
        if kind == "hold":
            holds[bid] = holds.get(bid, 0) + abs(amount)
        elif kind == "release":
            releases[bid] = releases.get(bid, 0) + amount

    for bid in batch_order:
        merchant = batches[bid]["merchant"]
        if merchant and merchant not in opening:
            opening[merchant] = 0
            merchant_order.append(merchant)

    closing = {}
    for merchant in merchant_order:
        closing[merchant] = opening.get(merchant, 0)
    for bid in batch_order:
        merchant = batches[bid]["merchant"]
        closing[merchant] = (
            closing.get(merchant, 0) + holds.get(bid, 0) - releases.get(bid, 0)
        )

    bank = []
    seen = set()
    for row in _table(files, "bank"):
        rid = (row.get("id") or "").strip()
        if not rid or rid in seen:
            continue
        day = parse_date(row.get("date"))
        if day is None or cutoff is None or day > cutoff:
            continue
        seen.add(rid)
        memo = split_ids(row.get("memo"))
        bank.append(
            {
                "id": rid,
                "pool": (row.get("pool") or "").strip(),
                "date": day,
                "cents": to_int(row.get("cents")),
                "eligible": split_ids(row.get("eligible")),
                "memo": memo if memo else None,
            }
        )

    for bid in batch_order:
        batches[bid]["net"] = net[bid]
        batches[bid]["window_end"] = window_end(batches[bid]["date"], holidays)

    return {
        "cutoff": cutoff,
        "holidays": holidays,
        "merchant_order": merchant_order,
        "opening": opening,
        "batch_order": batch_order,
        "batches": batches,
        "net": net,
        "closing": closing,
        "bank": bank,
    }
