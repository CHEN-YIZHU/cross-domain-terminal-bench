"""Private reproducible export fixtures, generated from explicit contractual nets."""

import random

# Profile = owners, target net units, deposit amounts with eligible batch indices.
P = ("BDDDCC", [2, 1, 1, 1, 2, 1], [(2, [0, 1, 3, 4]), (2, [0, 4]), (1, [1, 2, 5]), (1, [1, 2, 5])])
Q = ("EF", [1, 1], [(1, [0, 1])])
R = (
    "BBBCAD",
    [1, 2, 1, 2, 1, 1],
    [(1, [0, 2, 3, 4, 5]), (1, [0, 1, 2, 4, 5]), (2, [0, 2, 3, 4]), (2, [1, 3, 4, 5])],
)
CHAIN = ("ABCD", [1] * 4, [(1, [0, 2]), (1, [0, 1]), (1, [1, 3])])
AGG = ("XXXY", [6, 4, 10, 10], [(10, [0, 1, 2, 3]), (10, [0, 1, 2, 3])])
TIES = ("UVWXYZ", [1] * 6, [(1, list(range(6)))] * 2)
CLEAR = ("CCD", [3, 4, 7], [(7, [0, 1, 2])])
NONE = ("GG", [1, 1], [])
MEMO = ("AABB", [1, 2, 3, 3], [(3, [0, 1, 2, 3]), (3, [0, 1, 2, 3])])
WINDOW = ("ABCDE", [1] * 5, [(1, [0, 1, 2, 3, 4])])


def build(specs, seed=1, linked=False, variant=""):
    rng = random.Random(90177 + seed)

    def code():
        return "z" + format(rng.getrandbits(64), "016x")

    case = dict(
        cutoff="2026-06-16", holidays=["2026-06-15"], opening={}, batches=[], events=[], bank=[]
    )
    expected = {}
    closing = {}
    for ix, (profile, unit) in enumerate(specs):
        pool = code()
        owners, amounts, rows = profile
        batch = [code() for _ in owners]
        for i, (m, n) in enumerate(zip(owners, amounts)):
            merchant = ("group" if linked else "group" + str(ix)) + "_" + m
            if merchant not in closing:
                case["opening"][merchant] = closing[merchant] = rng.randrange(1000, 9000)
            expected[batch[i]] = unit * n
            day = "2026-06-11"
            if profile == WINDOW:
                day = ["2026-06-10", "2026-06-11", "2026-06-15", "2026-06-16", "2026-06-16"][i]
            case["batches"].append(dict(id=batch[i], merchant=merchant, pool=pool, date=day))
            fee, refund, hold, release = [rng.randrange(2, 120) for j in range(4)]
            closing[merchant] += hold - release
            # Two refunds with equal value and different event identities.
            values = [
                ("sale", n * unit + fee + refund * 2 + hold - release),
                ("fee", fee),
                ("refund", refund),
                ("refund", refund),
                ("hold", hold),
                ("release", release),
            ]
            # Ensure positive magnitudes for the smallest denominations.
            if values[0][1] <= 0:
                extra = 1 - values[0][1]
                values[0] = ("sale", 1)
                values[1] = ("fee", fee + extra)
            for kind, cents in values:
                event = dict(id=code(), batch=batch[i], date=day, kind=kind, cents=cents)
                case["events"].append(event)
                if kind == "hold" or rng.randrange(4) == 0:
                    case["events"].append(event.copy())
            case["events"].append(
                dict(
                    id=code(),
                    batch=batch[i],
                    date="2026-06-17",
                    kind="hold",
                    cents=rng.randrange(1, 300),
                )
            )
        for j, (n, indices) in enumerate(rows):
            memo = None
            if profile == MEMO and j == 0:
                memo = [batch[1], batch[0]] if variant != "reverse" else [batch[3]]
            if profile == CLEAR and variant == "memo":
                memo = [batch[2]]
            when = "2026-06-16"
            if profile == WINDOW:
                when = "2026-06-14" if variant == "weekend" else "2026-06-15"
            eligible = [batch[i] for i in indices]
            if ix:
                eligible.append(case["batches"][0]["id"])
            rng.shuffle(eligible)
            case["bank"].append(
                dict(id=code(), date=when, pool=pool, cents=n * unit, eligible=eligible, memo=memo)
            )
        # Future batch and deposit are both outside the as-of report.
        later = code()
        case["batches"].append(dict(id=later, merchant=merchant, pool=pool, date="2026-06-17"))
        case["events"].append(
            dict(id=code(), batch=later, date="2026-06-17", kind="sale", cents=333)
        )
        case["bank"].append(
            dict(id=code(), pool=pool, date="2026-06-17", cents=333, eligible=[later], memo=[later])
        )
    case["opening"]["idle"] = closing["idle"] = 710
    for key in ("events", "batches", "bank"):
        rng.shuffle(case[key])
    return case, expected, closing


def original_books():
    for j, (tag, profile, variant) in enumerate(
        [
            ("global", P, ""),
            ("mixed", R, ""),
            ("conditional", CHAIN, ""),
            ("all-equivalent", TIES, ""),
            ("uncertain-pair", AGG, ""),
            ("known", CLEAR, "memo"),
            ("unpaid", NONE, ""),
            ("memo-pair", MEMO, ""),
            ("memo-single", MEMO, "reverse"),
            ("holiday", WINDOW, ""),
            ("weekend", WINDOW, "weekend"),
            ("pair-or-single", CLEAR, ""),
        ]
    ):
        yield tag, build([(profile, 10001 + j * 87)], seed=31 + j, variant=variant)
    for j in range(6):
        yield "allocation-" + str(j), build([(P, 10000 + 41 * j), (Q, 5000 + 109 * j)], seed=70 + j)
    for j in range(5):
        jobs = [
            (P, 6300 + j * 700),
            (R, 9200 - 433 * j),
            (CHAIN, 3800 + 211 * j),
            (AGG, 741 + j * 260),
        ]
        yield "shared-merchant-" + str(j), build(jobs, seed=94 + j, linked=True)
    for j in range(3):
        rng = random.Random(196 + j)
        jobs = [
            (profile, rng.randint(1000, 9000))
            for profile in [P, R, CHAIN, Q, AGG, TIES, P, CHAIN, R, TIES, AGG, P]
        ]
        yield "portfolio-" + str(j), build(jobs, seed=990 + j, linked=(j == 0))
    # Held-out eligibility graphs, independent of the hand-designed examples.
    for index in range(16):
        rng = random.Random(2231 + index)
        owners = "".join(rng.choice("JKLM") for i in range(5))
        amounts = [rng.choice((1, 1, 2)) for i in range(5)]
        sample = rng.sample(range(5), 3)
        edges = [
            (amounts[k], [i for i in range(5) if i == k or rng.random() < 0.76]) for k in sample
        ]
        profile = (owners, amounts, edges)
        jobs = [(profile, 1848 + index * 97)]
        if index % 2:
            jobs.extend([(rng.choice([R, CHAIN, P]), 4279), (Q, 3107)])
        yield "graph-" + str(index), build(jobs, seed=840 + index)
    # A hold can be recorded before the contractual batch date. Its reserve
    # belongs to the later close. Two equally sized pools are not fungible.
    case, net, closing = build([(Q, 4300), (Q, 4300)], seed=1891)
    later = next(b for b in case["batches"] if b["date"] > case["cutoff"])
    case["events"].append(dict(id="early-hold", batch=later["id"], date=case["cutoff"],
                               kind="hold", cents=137))
    yield "early-hold", (case, net, closing)
    # Local eligibility is insufficient. The second deposit forces the first.
    forced = ("ABC", [1,1,1], [(1,[0,1]),(1,[1]),(1,[0,2])])
    for j, profile in enumerate((forced, AGG, CHAIN, P, NONE, TIES)):
        yield "revision-"+str(j), build([(profile,1300+j)],seed=821+j)

def cases():
    from datetime import date, timedelta
    for i,(name,record) in enumerate(original_books()):
        case,net,closing=record
        if i % 3:
            def shift(value):
                return (date.fromisoformat(value)+timedelta(weeks=2*i-27)).isoformat()
            case["cutoff"]=shift(case["cutoff"])
            case["holidays"]=[shift(d) for d in case["holidays"]]
            for key in ("events","bank","batches"):
                for row in case[key]:
                    row["date"]=shift(row["date"])
        yield name,(case,net,closing)
