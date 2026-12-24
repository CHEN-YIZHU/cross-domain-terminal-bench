"""Reconstruct the closing books from the raw exports available at cutoff.

Implements the reading rules of contracts/exports.md and the book
reconstruction rules of contracts/settlement.md:

* discard event revisions received after cutoff, then take the highest
  remaining revision per globally unique event id (never falling back),
* a latest ``void`` cancels the event, a latest ``posted`` replaces every
  earlier revision,
* then apply the event date and batch cutoffs to that single winner row,
* batch nets are ``sale - refund - fee - hold + release``,
* closing reserves are ``opening + holds - releases``.
"""

import csv
import datetime
import io

__all__ = ["reconstruct", "parse_date", "parse_int", "read_csv"]

_NET_SIGN = {"sale": 1, "refund": -1, "fee": -1, "hold": -1, "release": 1}
_RESERVE_SIGN = {"hold": 1, "release": -1}
_EVENT_FILES = ("transactions.csv", "refunds.csv", "reserves.csv")
_ONE_DAY = datetime.timedelta(days=1)


# ---------------------------------------------------------------------------
# low level parsing helpers
# ---------------------------------------------------------------------------
def read_csv(text):
    """Parse one CSV text into a list of header-keyed row dictionaries."""
    if text is None:
        return []
    if not isinstance(text, str):
        try:
            text = text.decode("utf-8")
        except Exception:
            text = str(text)
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        return []
    rows = []
    try:
        reader = csv.DictReader(io.StringIO(text))
    except Exception:
        return []
    for row in reader:
        out = {}
        for key, val in row.items():
            if key is None:
                continue
            name = key.strip()
            out[name] = val.strip() if isinstance(val, str) else ""
        rows.append(out)
    return rows


def parse_date(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def parse_int(value):
    value = (value or "").strip()
    if not value:
        return 0
    try:
        return int(value)
    except ValueError:
        try:
            return int(float(value))
        except ValueError:
            return 0


def pick(row, *names):
    """Fetch the first present column among ``names`` (case-insensitive)."""
    for name in names:
        if name in row:
            return row[name]
    lowered = dict((k.lower(), v) for k, v in row.items())
    for name in names:
        key = name.lower()
        if key in lowered:
            return lowered[key]
    return ""


def split_ids(raw):
    """Split a ``|`` separated ID list (tolerating stray separators)."""
    if not raw:
        return []
    cleaned = raw.replace(",", "|").replace(";", "|")
    return [tok.strip() for tok in cleaned.split("|") if tok.strip()]


def _first_row(rows):
    for row in rows:
        if any(v for v in row.values()):
            return row
    return rows[0] if rows else {}


# ---------------------------------------------------------------------------
# business day calendar
# ---------------------------------------------------------------------------
class Calendar(object):
    """Working-day helper: weekends plus the listed holidays are non-working."""

    def __init__(self, holidays):
        self.holidays = set(holidays)
        self._cache = {}

    def is_business_day(self, day):
        return day.weekday() < 5 and day not in self.holidays

    def second_following_business_day(self, day):
        cached = self._cache.get(day)
        if cached is not None:
            return cached
        seen = 0
        cur = day
        result = day
        while seen < 2:
            cur = cur + _ONE_DAY
            if self.is_business_day(cur):
                seen += 1
                result = cur
        self._cache[day] = result
        return result

    def window(self, batch_date):
        """Inclusive (first, last) deposit dates that settle ``batch_date``."""
        return (batch_date, self.second_following_business_day(batch_date))


# ---------------------------------------------------------------------------
# reconstruction
# ---------------------------------------------------------------------------
def reconstruct(files):
    """Rebuild the books from the export mapping ``files``."""
    cutoff_rows = read_csv(files.get("close.csv"))
    cutoff = parse_date(pick(_first_row(cutoff_rows), "cutoff", "date", "as_of"))
    if cutoff is None:
        for row in cutoff_rows:
            for value in row.values():
                parsed = parse_date(value)
                if parsed is not None:
                    cutoff = parsed
                    break
            if cutoff is not None:
                break
    if cutoff is None:
        cutoff = datetime.date(1, 1, 1)

    holidays = set()
    for row in read_csv(files.get("holidays.csv")):
        raw = pick(row, "date", "holiday", "day")
        tokens = split_ids(raw) if ("|" in raw or ";" in raw or "," in raw) else [raw]
        for token in tokens:
            parsed = parse_date(token)
            if parsed is not None:
                holidays.add(parsed)
    calendar = Calendar(holidays)

    # merchants and opening reserves -------------------------------------
    opening = {}
    for row in read_csv(files.get("merchants.csv")):
        merchant = pick(row, "merchant", "id")
        if not merchant:
            continue
        amount = parse_int(pick(row, "opening", "cents", "reserve"))
        opening[merchant] = opening.get(merchant, 0) + amount

    # included batches (contractual settlement date through cutoff) ------
    batches = {}
    for row in read_csv(files.get("batches.csv")):
        bid = pick(row, "id", "batch")
        if not bid or bid in batches:
            continue
        date = parse_date(pick(row, "date", "settlement_date"))
        if date is None or date > cutoff:
            continue
        merchant = pick(row, "merchant")
        batches[bid] = {
            "id": bid,
            "pool": pick(row, "pool"),
            "merchant": merchant,
            "date": date,
        }
        opening.setdefault(merchant, 0)

    # effective events ---------------------------------------------------
    winner = {}
    for fname in _EVENT_FILES:
        for row in read_csv(files.get(fname)):
            eid = pick(row, "id", "event")
            if not eid:
                continue
            received_raw = pick(row, "received", "received_date")
            received = parse_date(received_raw)
            if received is not None and received > cutoff:
                continue
            revision = parse_int(pick(row, "revision", "rev"))
            prior = winner.get(eid)
            if prior is None or revision > prior[0]:
                winner[eid] = (revision, row)

    net = dict((bid, 0) for bid in batches)
    closing = dict(opening)
    for eid, entry in winner.items():
        row = entry[1]
        status = pick(row, "status", "state").strip().lower()
        if status and status != "posted":
            # a latest void cancels the event; only posted rows are effective.
            # Never fall back to an earlier revision of the same event.
            continue
        kind = pick(row, "kind", "type").strip().lower()
        batch_id = pick(row, "batch", "batch_id")
        date = parse_date(pick(row, "date", "event_date"))
        cents = parse_int(pick(row, "cents", "amount"))
        if date is None or date > cutoff:
            continue
        batch = batches.get(batch_id)
        if batch is None:
            continue
        sign = _NET_SIGN.get(kind)
        if sign:
            net[batch_id] += sign * cents
        reserve_sign = _RESERVE_SIGN.get(kind)
        if reserve_sign:
            merchant = batch["merchant"]
            closing[merchant] = closing.get(merchant, 0) + reserve_sign * cents

    # included bank rows -------------------------------------------------
    bank_rows = []
    for row in read_csv(files.get("bank.csv")):
        rid = pick(row, "id")
        if not rid:
            continue
        date = parse_date(pick(row, "date"))
        if date is None or date > cutoff:
            continue
        eligible_ids = split_ids(pick(row, "eligible"))
        memo_ids = split_ids(pick(row, "memo"))
        bank_rows.append(
            {
                "id": rid,
                "pool": pick(row, "pool"),
                "date": date,
                "cents": parse_int(pick(row, "cents", "amount")),
                # an empty whitelist column carries no restriction
                "eligible": set(eligible_ids) if eligible_ids else None,
                "memo": memo_ids if memo_ids else None,
            }
        )

    merchants = set(opening)
    for batch in batches.values():
        merchants.add(batch["merchant"])

    return {
        "cutoff": cutoff,
        "calendar": calendar,
        "opening": opening,
        "closing": closing,
        "merchants": sorted(m for m in merchants if m),
        "batches": batches,
        "net": net,
        "bank": bank_rows,
    }
