"""Reconstruct the contractual closing books from the raw exports."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta

EVENT_FILES = ("transactions.csv", "refunds.csv", "reserves.csv")

SIGN = {
    "sale": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
    "release": 1,
}

TRACKED = ("sale", "refund", "fee", "hold", "release")


class Book(object):
    """Plain container for the reconstructed close."""

    __slots__ = (
        "cutoff",
        "holidays",
        "merchants",
        "opening",
        "batches",
        "batch_by_id",
        "net",
        "closing",
        "banks",
    )

    def __init__(self):
        self.cutoff = date.max
        self.holidays = frozenset()
        self.merchants = []
        self.opening = {}
        self.batches = []
        self.batch_by_id = {}
        self.net = {}
        self.closing = {}
        self.banks = []


def read_rows(files, name):
    """Parse one export into a list of dicts keyed by the header names."""
    text = files.get(name)
    if text is None:
        return []
    if text[:1] == "\ufeff":
        text = text[1:]
    if not text.strip():
        return []
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = []
    header = None
    for record in reader:
        if header is None:
            header = [(_clean(cell)).replace("\ufeff", "") for cell in record]
            continue
        if not record:
            continue
        populated = False
        for cell in record:
            if _clean(cell):
                populated = True
                break
        if not populated and all(not _clean(h) for h in header):
            continue
        row = {}
        for position, column in enumerate(header):
            if not column:
                continue
            row[column] = _clean(record[position]) if position < len(record) else ""
        rows.append(row)
    return rows


def _clean(value):
    if value is None:
        return ""
    return value.strip()


def _field(row, name):
    value = row.get(name)
    if value is None:
        return ""
    return value.strip()


def as_date(text):
    return date.fromisoformat(text.strip())


def as_int(text):
    return int(text.strip(), 10)


def _canonical(row):
    return tuple(sorted((k, v) for k, v in row.items()))


def _split_ids(text):
    out = []
    seen = set()
    for piece in text.split("|"):
        piece = piece.strip()
        if piece and piece not in seen:
            seen.add(piece)
            out.append(piece)
    return out


def _cutoff(files):
    rows = read_rows(files, "close.csv")
    for row in rows:
        text = _field(row, "cutoff")
        if text:
            try:
                return as_date(text)
            except ValueError:
                continue
    return date.max


def _holidays(files):
    out = set()
    for row in read_rows(files, "holidays.csv"):
        text = _field(row, "date")
        if not text:
            continue
        try:
            out.add(as_date(text))
        except ValueError:
            continue
    return frozenset(out)


def _merchants(files):
    opening = {}
    for row in read_rows(files, "merchants.csv"):
        merchant = _field(row, "merchant")
        if not merchant:
            continue
        try:
            value = as_int(_field(row, "opening"))
        except (TypeError, ValueError):
            continue
        opening[merchant] = value
    return opening


def _batches(files, cutoff):
    records = {}
    for row in read_rows(files, "batches.csv"):
        bid = _field(row, "id")
        if not bid:
            continue
        try:
            when = as_date(_field(row, "date"))
        except ValueError:
            continue
        if when > cutoff:
            continue
        record = {
            "id": bid,
            "pool": _field(row, "pool"),
            "merchant": _field(row, "merchant"),
            "date": when,
        }
        key = (when, record["pool"], record["merchant"])
        old = records.get(bid)
        if old is None or key < old[0]:
            records[bid] = (key, record)
    batches = [records[bid][1] for bid in sorted(records)]
    return batches


def _events(files, cutoff):
    """Resolve overlapping event revisions to the effective posted rows."""
    winner = {}
    for name in EVENT_FILES:
        for row in read_rows(files, name):
            eid = _field(row, "id")
            if not eid:
                continue
            try:
                revision = as_int(_field(row, "revision"))
                received = as_date(_field(row, "received"))
            except (TypeError, ValueError):
                continue
            if received > cutoff:
                continue
            current = winner.get(eid)
            if current is None:
                winner[eid] = (revision, _canonical(row), row)
                continue
            if revision > current[0]:
                winner[eid] = (revision, _canonical(row), row)
            elif revision == current[0] and _canonical(row) < current[1]:
                winner[eid] = (revision, _canonical(row), row)
    return winner


def _banks(files, cutoff):
    records = {}
    for row in read_rows(files, "bank.csv"):
        bid = _field(row, "id")
        if not bid:
            continue
        try:
            when = as_date(_field(row, "date"))
            cents = as_int(_field(row, "cents"))
        except (TypeError, ValueError):
            continue
        if when > cutoff:
            continue
        memo_text = _field(row, "memo")
        record = {
            "id": bid,
            "pool": _field(row, "pool"),
            "date": when,
            "cents": cents,
            "eligible": _split_ids(_field(row, "eligible")),
            "memo": _split_ids(memo_text) if memo_text else None,
        }
        key = (when, cents, record["pool"])
        old = records.get(bid)
        if old is None or key < old[0]:
            records[bid] = (key, record)
    return [records[bid][1] for bid in sorted(records)]


def build_book(files):
    book = Book()
    if not isinstance(files, dict):
        files = dict(files or {})
    cutoff = _cutoff(files)
    book.cutoff = cutoff
    book.holidays = _holidays(files)
    book.opening = _merchants(files)
    book.batches = _batches(files, cutoff)
    book.batch_by_id = {b["id"]: b for b in book.batches}
    winner = _events(files, cutoff)

    net = {b["id"]: 0 for b in book.batches}
    closing = dict(book.opening)
    for eid in sorted(winner):
        row = winner[eid][2]
        if _field(row, "status").lower() != "posted":
            continue
        try:
            when = as_date(_field(row, "date"))
            cents = as_int(_field(row, "cents"))
        except (TypeError, ValueError):
            continue
        if when > cutoff:
            continue
        bid = _field(row, "batch")
        batch = book.batch_by_id.get(bid)
        if batch is None:
            continue
        kind = _field(row, "kind").lower()
        if kind not in TRACKED:
            continue
        net[bid] += SIGN[kind] * cents
        if kind in ("hold", "release"):
            merchant = batch["merchant"]
            delta = cents if kind == "hold" else -cents
            closing[merchant] = closing.get(merchant, 0) + delta

    book.net = net
    book.closing = closing
    book.banks = _banks(files, cutoff)

    known = set(book.opening)
    known.update(closing)
    known.update(b["merchant"] for b in book.batches)
    book.merchants = sorted(known)
    return book
