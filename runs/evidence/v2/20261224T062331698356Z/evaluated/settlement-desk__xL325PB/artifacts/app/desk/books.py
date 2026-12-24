"""Reconstruct the effective settlement books from the raw CSV exports."""

from datetime import date, timedelta

from .csvio import table

EVENT_FILES = ("transactions", "refunds", "reserves")

SIGNS = {
    "sale": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
    "release": 1,
}


def text_of(files, name):
    """Look up one export's CSV text by basename."""
    if not files:
        return ""
    for key in (name + ".csv", name):
        if key in files:
            return files[key]
    for key, value in files.items():
        if key.rsplit("/", 1)[-1] in (name + ".csv", name):
            return value
    return ""


def rows_of(files, name):
    return table(text_of(files, name))


def day(text):
    return date.fromisoformat(text)


def integer(text):
    return int(text)


class Book(object):
    def __init__(self):
        self.cutoff = None
        self.holidays = set()
        self.opening = {}
        self.merchants = []
        self.batches = {}
        self.net = {}
        self.closing = {}
        self.bank = []
        self.events = []


def _winners(files, cutoff):
    """Latest revision received by the cutoff for each event id."""
    best = {}
    for name in EVENT_FILES:
        for row in rows_of(files, name):
            event_id = row.get("id")
            if not event_id:
                continue
            try:
                revision = integer(row.get("revision") or 0)
                received = day(row["received"])
            except (KeyError, TypeError, ValueError):
                continue
            if received > cutoff:
                continue
            current = best.get(event_id)
            if current is None or revision > current[0]:
                best[event_id] = (revision, row)
    return best


def build(files):
    book = Book()

    close_rows = rows_of(files, "close")
    if not close_rows:
        raise ValueError("close.csv is required")
    book.cutoff = cutoff = day(close_rows[0]["cutoff"])

    for row in rows_of(files, "holidays"):
        value = row.get("date")
        if value:
            book.holidays.add(day(value))

    for row in rows_of(files, "merchants"):
        name = row.get("merchant")
        if not name:
            continue
        if name not in book.opening:
            book.opening[name] = integer(row.get("opening") or 0)
    book.merchants = sorted(book.opening)

    for row in rows_of(files, "batches"):
        batch_id = row.get("id")
        if not batch_id:
            continue
        try:
            when = day(row["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if when > cutoff:
            continue
        if batch_id in book.batches:
            continue
        book.batches[batch_id] = (row.get("pool", ""), row.get("merchant", ""), when)

    net = dict((batch_id, 0) for batch_id in book.batches)
    holds = {}
    releases = {}
    events = []

    for revision, row in _winners(files, cutoff).values():
        if (row.get("status") or "").strip().lower() != "posted":
            continue
        batch_id = row.get("batch")
        if batch_id not in book.batches:
            continue
        try:
            when = day(row["date"])
            cents = integer(row["cents"])
        except (KeyError, TypeError, ValueError):
            continue
        if when > cutoff:
            continue
        kind = (row.get("kind") or "").strip().lower()
        sign = SIGNS.get(kind)
        if sign is None:
            continue
        net[batch_id] += sign * cents
        if kind == "hold":
            holds[batch_id] = holds.get(batch_id, 0) + cents
        elif kind == "release":
            releases[batch_id] = releases.get(batch_id, 0) + cents
        events.append((row.get("id", ""), batch_id, when, kind, cents, revision))

    book.net = net
    book.events = events

    closing = dict((name, book.opening[name]) for name in book.merchants)
    for batch_id in book.batches:
        merchant = book.batches[batch_id][1]
        if merchant not in closing:
            closing[merchant] = 0
        closing[merchant] += holds.get(batch_id, 0) - releases.get(batch_id, 0)
    book.closing = closing

    bank = []
    for row in rows_of(files, "bank"):
        bank_id = row.get("id")
        if not bank_id:
            continue
        try:
            when = day(row["date"])
            cents = integer(row["cents"])
        except (KeyError, TypeError, ValueError):
            continue
        if when > cutoff:
            continue
        bank.append(
            {
                "id": bank_id,
                "pool": row.get("pool", ""),
                "date": when,
                "cents": cents,
                "eligible": row.get("eligible", ""),
                "memo": row.get("memo", ""),
            }
        )
    bank.sort(key=lambda r: r["id"])
    book.bank = bank
    return book


def business_day(value, holidays):
    return value.weekday() < 5 and value not in holidays


def window_end(start, holidays):
    """Second following business day, counting business days after ``start``."""
    value = start
    counted = 0
    while counted < 2:
        value += timedelta(days=1)
        if business_day(value, holidays):
            counted += 1
    return value


def all_merchants(book):
    names = set(book.merchants)
    names.update(book.opening)
    names.update(book.closing)
    for info in book.batches.values():
        names.add(info[1])
    return sorted(names)
