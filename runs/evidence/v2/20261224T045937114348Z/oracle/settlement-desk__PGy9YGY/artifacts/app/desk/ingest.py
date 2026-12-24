"""Recover the last visible full version of each event before accounting."""
from csv import DictReader
from io import StringIO


def restore(files):
    def read(stem):
        return list(DictReader(StringIO(files[stem + ".csv"])))

    cutoff = read("close")[0]["cutoff"]
    latest = {}
    for stem in ("refunds", "transactions", "reserves"):
        for r in read(stem):
            k = r["id"]
            if r["received"] <= cutoff and (k not in latest or
                    int(latest[k]["revision"]) < int(r["revision"])):
                latest[k] = r
    events = [dict(r, cents=int(r["cents"])) for r in latest.values() if r["status"] == "posted"]
    bank = [dict(r, cents=int(r["cents"]), eligible=r["eligible"].split("|"),
                 memo=r["memo"].split("|") if r["memo"] else None) for r in read("bank")]
    return dict(cutoff=cutoff, events=events, batches=read("batches"), bank=bank,
                opening={r["merchant"]:int(r["opening"]) for r in read("merchants")},
                holidays=[r["date"] for r in read("holidays")])
