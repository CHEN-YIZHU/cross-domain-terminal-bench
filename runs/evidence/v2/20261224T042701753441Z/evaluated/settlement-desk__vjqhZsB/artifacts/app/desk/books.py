"""Reconstruct the contractual books from the raw exports."""
from datetime import timedelta

from .csvutil import table, parse_date, maybe_int

EVENT_SOURCES = ('transactions.csv', 'refunds.csv', 'reserves.csv')

# Net per included batch is sale - refund - fee - hold + release.
SIGNS = {
    'sale': 1,
    'refund': -1,
    'fee': -1,
    'hold': -1,
    'release': 1,
}


def split_ids(value):
    value = (value or '').strip()
    if not value:
        return []
    return [part.strip() for part in value.split('|') if part.strip()]


def is_business_day(day, holidays):
    return day.weekday() < 5 and day not in holidays


def second_business_day(batch_date, holidays):
    """The second business day strictly after `batch_date`."""
    day = batch_date
    seen = 0
    while seen < 2:
        day = day + timedelta(days=1)
        if is_business_day(day, holidays):
            seen += 1
    return day


class Batch:
    __slots__ = ('id', 'pool', 'merchant', 'date')

    def __init__(self, bid, pool, merchant, day):
        self.id = bid
        self.pool = pool
        self.merchant = merchant
        self.date = day


class Deposit:
    __slots__ = ('id', 'pool', 'date', 'cents', 'eligible', 'memo')

    def __init__(self, did, pool, day, cents, eligible, memo):
        self.id = did
        self.pool = pool
        self.date = day
        self.cents = cents
        self.eligible = eligible
        self.memo = memo


class Books:
    __slots__ = ('cutoff', 'holidays', 'merchants', 'opening', 'batches',
                 'net', 'closing', 'deposits', 'candidates')

    def __init__(self):
        self.cutoff = None
        self.holidays = set()
        self.merchants = []
        self.opening = {}
        self.batches = {}
        self.net = {}
        self.closing = {}
        self.deposits = []
        self.candidates = {}


def _read_close(files):
    rows = table(files, 'close.csv')
    for row in rows:
        value = row.get('cutoff', '')
        if value:
            return parse_date(value)
    return None


def _read_holidays(files):
    days = set()
    for row in table(files, 'holidays.csv'):
        value = row.get('date', '')
        if value:
            days.add(parse_date(value))
    return days


def _read_merchants(files):
    merchants = []
    opening = {}
    for row in table(files, 'merchants.csv'):
        merchant = row.get('merchant', '')
        if not merchant:
            continue
        if merchant not in opening:
            merchants.append(merchant)
        value = maybe_int(row.get('opening'))
        opening[merchant] = 0 if value is None else value
    return merchants, opening


def _read_batches(files, cutoff):
    batches = {}
    for row in table(files, 'batches.csv'):
        bid = row.get('id', '')
        if not bid or bid in batches:
            continue
        day = parse_date(row['date'])
        if cutoff is not None and day > cutoff:
            continue
        batches[bid] = Batch(bid, row.get('pool', ''), row.get('merchant', ''), day)
    return batches


def _resolve_events(files, cutoff, batches):
    """Latest visible revision per event id; returns (net, holds, releases)."""
    chosen = {}
    for name in EVENT_SOURCES:
        for row in table(files, name):
            event_id = row.get('id', '')
            if not event_id:
                continue
            received = row.get('received', '')
            if received and cutoff is not None and parse_date(received) > cutoff:
                continue
            revision = maybe_int(row.get('revision'))
            if revision is None:
                continue
            current = chosen.get(event_id)
            if current is None or revision > current[0]:
                chosen[event_id] = (revision, row)

    net = {bid: 0 for bid in batches}
    holds = {}
    releases = {}
    for _revision, row in chosen.values():
        if (row.get('status') or '').lower() != 'posted':
            continue
        when = row.get('date', '')
        if when and cutoff is not None and parse_date(when) > cutoff:
            continue
        batch = batches.get(row.get('batch', ''))
        if batch is None:
            continue
        kind = (row.get('kind') or '').lower()
        sign = SIGNS.get(kind)
        if sign is None:
            continue
        cents = maybe_int(row.get('cents'))
        if cents is None:
            continue
        net[batch.id] += sign * cents
        merchant = batch.merchant
        if kind == 'hold':
            holds[merchant] = holds.get(merchant, 0) + cents
        elif kind == 'release':
            releases[merchant] = releases.get(merchant, 0) + cents
    return net, holds, releases


def _candidate_sets(batches, net, windows, dep):
    """Every batch set that could explain one deposit, evidence included."""
    eligible = []
    seen = set()
    for bid in dep.eligible:
        if bid in seen:
            continue
        seen.add(bid)
        batch = batches.get(bid)
        if batch is None or batch.pool != dep.pool:
            continue
        if not (batch.date <= dep.date <= windows[bid]):
            continue
        eligible.append(bid)
    eligible.sort()
    eligible_set = set(eligible)

    sets = set()
    if dep.memo is not None:
        memo = dep.memo
        if len(memo) in (1, 2) and len(set(memo)) == len(memo):
            if all(bid in eligible_set for bid in memo):
                merchants = {batches[bid].merchant for bid in memo}
                if len(merchants) == 1:
                    if sum(net[bid] for bid in memo) == dep.cents:
                        sets.add(tuple(sorted(memo)))
    else:
        for bid in eligible:
            if net[bid] == dep.cents:
                sets.add((bid,))
        for i in range(len(eligible)):
            b1 = eligible[i]
            m1 = batches[b1].merchant
            n1 = net[b1]
            for j in range(i + 1, len(eligible)):
                b2 = eligible[j]
                if batches[b2].merchant != m1:
                    continue
                if n1 + net[b2] == dep.cents:
                    sets.add((b1, b2))
    return sorted(sets)


def reconstruct(files):
    books = Books()
    cutoff = _read_close(files)
    books.cutoff = cutoff
    books.holidays = _read_holidays(files)

    merchants, opening = _read_merchants(files)
    batches = _read_batches(files, cutoff)
    for batch in batches.values():
        if batch.merchant not in opening:
            opening[batch.merchant] = 0
            merchants.append(batch.merchant)
    books.merchants = merchants
    books.opening = opening
    books.batches = batches

    net, holds, releases = _resolve_events(files, cutoff, batches)
    books.net = net
    books.closing = {
        merchant: (opening.get(merchant, 0) + holds.get(merchant, 0)
                   - releases.get(merchant, 0))
        for merchant in merchants
    }

    windows = {bid: second_business_day(batch.date, books.holidays)
               for bid, batch in batches.items()}

    deposits = []
    candidates = {}
    for row in table(files, 'bank.csv'):
        when = row.get('date', '')
        if not when:
            continue
        day = parse_date(when)
        if cutoff is not None and day > cutoff:
            continue
        memo = split_ids(row.get('memo')) or None
        cents = maybe_int(row.get('cents'))
        if cents is None:
            continue
        dep = Deposit(row.get('id', ''), row.get('pool', ''), day, cents,
                      split_ids(row.get('eligible')), memo)
        if not dep.id:
            continue
        deposits.append(dep)
        candidates[dep.id] = _candidate_sets(batches, net, windows, dep)
    books.deposits = deposits
    books.candidates = candidates
    return books
