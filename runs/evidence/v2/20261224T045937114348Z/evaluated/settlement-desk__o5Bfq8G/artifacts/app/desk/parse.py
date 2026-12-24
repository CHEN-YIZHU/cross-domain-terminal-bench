"""Parsing and event resolution for the closing exports."""

import csv
import io
from datetime import date, timedelta

EVENT_FILES = (
    ("transactions.csv", ("sale", "fee")),
    ("refunds.csv", ("refund",)),
    ("reserves.csv", ("hold", "release")),
)

SIGNED_KINDS = {
    "sale": 1,
    "release": 1,
    "refund": -1,
    "fee": -1,
    "hold": -1,
}


def _text(files, name):
    value = files.get(name)
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if value.startswith("\ufeff"):
        value = value[1:]
    return value


def _rows(files, name):
    text = _text(files, name)
    if not text:
        return []
    reader = csv.DictReader(io.StringIO(text, newline=""))
    out = []
    for row in reader:
        if row is None:
            continue
        out.append(row)
    return out


def _s(row, key):
    value = row.get(key)
    if value is None:
        return ""
    return value.strip()


def _int(row, key):
    return int(_s(row, key), 10)


def _date(row, key):
    return date.fromisoformat(_s(row, key))


def split_ids(value):
    if value is None:
        return []
    out = []
    for piece in value.split("|"):
        piece = piece.strip()
        if piece:
            out.append(piece)
    return out


def cutoff_of(files):
    for row in _rows(files, "close.csv"):
        value = _s(row, "cutoff")
        if value:
            return date.fromisoformat(value)
    raise ValueError("close.csv has no cutoff")


def holidays_of(files):
    out = set()
    for row in _rows(files, "holidays.csv"):
        value = _s(row, "date")
        if value:
            out.add(date.fromisoformat(value))
    return out


def merchants_of(files):
    opening = {}
    for row in _rows(files, "merchants.csv"):
        name = _s(row, "merchant")
        if not name:
            continue
        opening[name] = _int(row, "opening")
    return opening


def batches_of(files, cutoff):
    batches = {}
    for row in _rows(files, "batches.csv"):
        bid = _s(row, "id")
        if not bid or bid in batches:
            continue
        day = _date(row, "date")
        if day > cutoff:
            continue
        batches[bid] = {
            "id": bid,
            "pool": _s(row, "pool"),
            "merchant": _s(row, "merchant"),
            "date": day,
        }
    return batches


def events_of(files, cutoff, batches):
    best = {}
    for filename, _kinds in EVENT_FILES:
        for row in _rows(files, filename):
            eid = _s(row, "id")
            if not eid:
                continue
            received = _date(row, "received")
            if received > cutoff:
                continue
            revision = _int(row, "revision")
            prev = best.get(eid)
            if prev is None or revision > prev[0]:
                best[eid] = (revision, row)
    events = []
    for eid in sorted(best):
        _, row = best[eid]
        if _s(row, "status") != "posted":
            continue
        day = _date(row, "date")
        if day > cutoff:
            continue
        batch_id = _s(row, "batch")
        if batch_id not in batches:
            continue
        events.append(
            {
                "id": eid,
                "batch": batch_id,
                "date": day,
                "kind": _s(row, "kind"),
                "cents": _int(row, "cents"),
            }
        )
    return events


def bank_of(files, cutoff):
    rows = []
    seen = set()
    for row in _rows(files, "bank.csv"):
        bid = _s(row, "id")
        if not bid or bid in seen:
            continue
        day = _date(row, "date")
        if day > cutoff:
            continue
        seen.add(bid)
        rows.append(
            {
                "id": bid,
                "pool": _s(row, "pool"),
                "date": day,
                "cents": _int(row, "cents"),
                "eligible": split_ids(row.get("eligible")),
                "memo": split_ids(row.get("memo")),
            }
        )
    return rows


def add_business_days(start, count, holidays):
    cur = start
    done = 0
    while done < count:
        cur = cur + timedelta(days=1)
        if cur.weekday() < 5 and cur not in holidays:
            done += 1
    return cur
