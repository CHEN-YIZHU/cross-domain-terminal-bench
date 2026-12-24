"""Reconstruct the contractual books from the raw exports."""

from datetime import date, timedelta


class Batch(object):
    __slots__ = ("id", "pool", "merchant", "day")

    def __init__(self, ident, pool, merchant, day):
        self.id = ident
        self.pool = pool
        self.merchant = merchant
        self.day = day


class Deposit(object):
    __slots__ = ("id", "pool", "day", "cents", "eligible", "memo")

    def __init__(self, ident, pool, day, cents, eligible, memo):
        self.id = ident
        self.pool = pool
        self.day = day
        self.cents = cents
        self.eligible = eligible
        self.memo = memo


_EVENT_FILES = ("transactions", "refunds", "reserves")
_SIGN = {
    "sale": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
    "release": 1,
}


def _day(text):
    return date.fromisoformat((text or "").strip())


def _int(text):
    return int((text or "").strip())


def _ids(text):
    out = []
    for piece in (text or "").split("|"):
        piece = piece.strip()
        if piece:
            out.append(piece)
    return out


def _weekday_free(day, holidays):
    return day.weekday() < 5 and day not in holidays


def settlement_window(batch_day, holidays):
    """Last day of the posting window: the second following business day."""
    day = batch_day
    counted = 0
    while counted < 2:
        day = day + timedelta(days=1)
        if _weekday_free(day, holidays):
            counted += 1
    return day


class Books(object):
    def __init__(self, cutoff, holidays, opening, batches, deposits, net, closing):
        self.cutoff = cutoff
        self.holidays = holidays
        self.opening = opening
        self.batches = batches
        self.deposits = deposits
        self.net = net
        self.closing = closing


def reconstruct(files, table):
    close_rows = table(files, "close")
    cutoff_text = ""
    if close_rows:
        cutoff_text = close_rows[0].get("cutoff", "")
    cutoff = _day(cutoff_text)

    holidays = set()
    for row in table(files, "holidays"):
        text = (row.get("date") or "").strip()
        if text:
            holidays.add(date.fromisoformat(text))

    opening = {}
    merchant_order = []
    for row in table(files, "merchants"):
        name = row.get("merchant", "")
        opening[name] = _int(row.get("opening", "0"))
        merchant_order.append(name)

    batches = {}
    for row in table(files, "batches"):
        ident = row.get("id", "")
        if ident in batches:
            continue
        day = _day(row.get("date", ""))
        if day > cutoff:
            continue
        batches[ident] = Batch(ident, row.get("pool", ""), row.get("merchant", ""), day)

    # Resolve the overlapping event histories.
    winners = {}
    for name in _EVENT_FILES:
        for row in table(files, name):
            received_text = (row.get("received") or "").strip()
            if received_text:
                if _day(received_text) > cutoff:
                    continue
            ident = row.get("id", "")
            rev = _int(row.get("revision", "0"))
            prev = winners.get(ident)
            if prev is None or rev > prev[0]:
                winners[ident] = (rev, row)

    net = dict((bid, 0) for bid in batches)
    held = {}
    released = {}
    for ident, (rev, row) in winners.items():
        status = (row.get("status") or "").strip()
        if status != "posted":
            continue
        event_day_text = (row.get("date") or "").strip()
        if event_day_text and _day(event_day_text) > cutoff:
            continue
        bid = row.get("batch", "")
        if bid not in batches:
            continue
        cents = _int(row.get("cents", "0"))
        kind = (row.get("kind") or "").strip()
        sign = _SIGN.get(kind)
        if sign is None:
            continue
        net[bid] += sign * cents
        merchant = batches[bid].merchant
        if kind == "hold":
            held[merchant] = held.get(merchant, 0) + cents
        elif kind == "release":
            released[merchant] = released.get(merchant, 0) + cents

    merchants = list(merchant_order)
    seen = set(merchants)
    for batch in batches.values():
        if batch.merchant not in seen:
            seen.add(batch.merchant)
            merchants.append(batch.merchant)

    closing = {}
    for m in merchants:
        closing[m] = opening.get(m, 0) + held.get(m, 0) - released.get(m, 0)

    deposits = []
    for row in table(files, "bank"):
        day_text = (row.get("date") or "").strip()
        if not day_text:
            continue
        day = _day(day_text)
        if day > cutoff:
            continue
        deposits.append(
            Deposit(
                row.get("id", ""),
                row.get("pool", ""),
                day,
                _int(row.get("cents", "0")),
                _ids(row.get("eligible", "")),
                _ids(row.get("memo", "")),
            )
        )

    return Books(cutoff, holidays, opening, batches, deposits, net, closing), merchants
