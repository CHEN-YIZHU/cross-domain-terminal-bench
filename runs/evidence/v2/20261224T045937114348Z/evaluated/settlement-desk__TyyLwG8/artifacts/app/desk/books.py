"""Reconstruct the effective books from the raw exports.

Everything here is pure: it takes the mapping of CSV text and returns the
included batches, their nets, the closing reserves per merchant and the
included bank rows (already filtered by their contractual window).
"""

import csv
import io
from datetime import date, timedelta

_EVENT_SOURCES = ("transactions", "refunds", "reserves")


def _rows(files, name):
    """Yield the CSV rows of ``name``.csv as dicts (header identified by name)."""
    text = files.get(name + ".csv", "")
    if text is None:
        return []
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text, newline=""))
    out = []
    for raw in reader:
        row = {}
        for key, value in raw.items():
            if key is None:
                continue
            row[key.strip()] = value if value is not None else ""
        out.append(row)
    return out


def _day(text):
    return date.fromisoformat(text.strip())


def _int(text):
    text = text.strip()
    if not text:
        return 0
    return int(text)


def read_cutoff(files):
    rows = _rows(files, "close")
    if not rows:
        return None
    return _day(rows[0]["cutoff"])


def read_holidays(files):
    days = set()
    for row in _rows(files, "holidays"):
        value = (row.get("date") or "").strip()
        if value:
            days.add(_day(value))
    return days


def read_opening(files):
    """merchant -> opening reserve in cents."""
    opening = {}
    for row in _rows(files, "merchants"):
        merchant = (row.get("merchant") or "").strip()
        if not merchant:
            continue
        opening[merchant] = _int(row.get("opening", "0"))
    return opening


def read_batches(files, cutoff):
    """Included batches: contractual date on or before cutoff.

    Returns a list of dicts in a deterministic order.
    """
    out = []
    for row in _rows(files, "batches"):
        batch_id = (row.get("id") or "").strip()
        if not batch_id:
            continue
        when = _day(row["date"])
        if when > cutoff:
            continue
        out.append(
            {
                "id": batch_id,
                "pool": (row.get("pool") or "").strip(),
                "merchant": (row.get("merchant") or "").strip(),
                "date": when,
            }
        )
    return out


def read_events(files, cutoff, included_batch_ids):
    """Apply the overlapping-history rules and return effective event rows.

    For each event id: drop revisions received after cutoff, keep the highest
    remaining revision, drop it when void, then apply the event date cutoff and
    the batch cutoff to that winning row only.
    """
    winners = {}
    for source in _EVENT_SOURCES:
        for row in _rows(files, source):
            event_id = (row.get("id") or "").strip()
            if not event_id:
                continue
            received_raw = (row.get("received") or "").strip()
            try:
                revision = _int(row.get("revision", "0"))
            except ValueError:
                continue
            if received_raw and _day(received_raw) > cutoff:
                # Revisions that had not arrived by the close do not exist yet.
                continue
            previous = winners.get(event_id)
            if previous is None or revision > previous[0]:
                winners[event_id] = (revision, row)

    events = []
    for event_id, (_revision, row) in winners.items():
        if (row.get("status") or "").strip() != "posted":
            continue
        when = _day((row.get("date") or "").strip())
        if when > cutoff:
            continue
        batch_id = (row.get("batch") or "").strip()
        if batch_id not in included_batch_ids:
            continue
        events.append(
            {
                "id": event_id,
                "batch": batch_id,
                "date": when,
                "kind": (row.get("kind") or "").strip(),
                "cents": _int(row.get("cents", "0")),
            }
        )
    return events


def read_bank(files, cutoff):
    """Included bank rows (deposits dated on or before cutoff)."""
    out = []
    for row in _rows(files, "bank"):
        deposit_id = (row.get("id") or "").strip()
        if not deposit_id:
            continue
        when = _day(row["date"])
        if when > cutoff:
            continue
        eligible_raw = (row.get("eligible") or "").strip()
        eligible = [part.strip() for part in eligible_raw.split("|")] if eligible_raw else []
        memo_raw = (row.get("memo") or "").strip()
        memo = [part.strip() for part in memo_raw.split("|")] if memo_raw else None
        out.append(
            {
                "id": deposit_id,
                "pool": (row.get("pool") or "").strip(),
                "date": when,
                "cents": _int(row.get("cents", "0")),
                "eligible": [e for e in eligible if e],
                "memo": [m for m in memo if m] if memo is not None else None,
            }
        )
    return out


def second_business_day(start, holidays):
    """The second following business day strictly after ``start``."""
    day = start
    counted = 0
    while counted < 2:
        day += timedelta(days=1)
        if day.weekday() >= 5 or day in holidays:
            continue
        counted += 1
    return day


def reconstruct(files):
    """Full reconstruction of the books as of cutoff."""
    cutoff = read_cutoff(files)
    holidays = read_holidays(files)
    opening = read_opening(files)
    batches = read_batches(files, cutoff)
    for position, batch in enumerate(batches):
        batch["index"] = position
        # A deposit must fall between the batch date and the second following
        # business day of the batch date, inclusive.
        batch["window_end"] = second_business_day(batch["date"], holidays)
    batch_ids = {b["id"] for b in batches}
    events = read_events(files, cutoff, batch_ids)

    net = {b["id"]: 0 for b in batches}
    held = {}
    released = {}
    for event in events:
        batch_id = event["batch"]
        kind = event["kind"]
        cents = event["cents"]
        if kind == "sale":
            net[batch_id] += cents
        elif kind == "refund":
            net[batch_id] -= cents
        elif kind == "fee":
            net[batch_id] -= cents
        elif kind == "hold":
            net[batch_id] -= cents
            held[batch_id] = held.get(batch_id, 0) + cents
        elif kind == "release":
            net[batch_id] += cents
            released[batch_id] = released.get(batch_id, 0) + cents
        else:
            # Unknown kinds carry no contractual meaning.
            continue

    merchants = set(opening)
    for batch in batches:
        merchants.add(batch["merchant"])
        if batch["merchant"] not in opening:
            opening[batch["merchant"]] = 0

    closing = {merchant: opening[merchant] for merchant in sorted(merchants)}
    for batch in batches:
        merchant = batch["merchant"]
        change = held.get(batch["id"], 0) - released.get(batch["id"], 0)
        closing[merchant] = closing.get(merchant, 0) + change

    deposits = read_bank(files, cutoff)

    return {
        "cutoff": cutoff,
        "holidays": holidays,
        "opening": opening,
        "merchants": sorted(merchants),
        "batches": batches,
        "events": events,
        "net": net,
        "closing": closing,
        "deposits": deposits,
    }


def completeness(deposit, batch, net):
    """Whether one deposit alone could be explained by one batch."""
    if batch["pool"] != deposit["pool"]:
        return False
    batch_id = batch["id"]
    if batch_id not in deposit["eligible"]:
        return False
    if not (batch["date"] <= deposit["date"] <= batch["window_end"]):
        return False
    memo = deposit["memo"]
    if memo is not None and (len(memo) != 1 or memo[0] != batch_id):
        return False
    return net[batch_id] == deposit["cents"]
