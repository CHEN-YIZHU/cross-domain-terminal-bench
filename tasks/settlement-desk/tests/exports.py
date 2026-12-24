"""Construct raw exports from known effective records. No candidate code here."""
import csv
import io
import random
from datetime import date, timedelta


def export(book, seed=0):
    rng = random.Random(573 + seed)
    files = {}

    def emit(name, header, rows):
        keys = header.split()
        if seed % 2:
            rng.shuffle(keys)
        rng.shuffle(rows)
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=keys, lineterminator="\r\n" if seed % 3 else "\n",
                           quoting=csv.QUOTE_ALL if seed % 5 == 2 else csv.QUOTE_MINIMAL)
        w.writeheader()
        w.writerows(rows)
        files[name + ".csv"] = out.getvalue()

    cut = book["cutoff"]
    late = (date.fromisoformat(cut) + timedelta(days=1)).isoformat()
    emit("close", "cutoff", [dict(cutoff=cut)])
    emit("holidays", "date", [dict(date=d) for d in book["holidays"]])
    emit("merchants", "merchant opening", [dict(merchant=m, opening=v) for m,v in book["opening"].items()])
    emit("batches", "id pool merchant date", book["batches"][:])
    emit("bank", "id pool date cents eligible memo",
         [dict(r, eligible="|".join(r["eligible"]), memo="|".join(r["memo"] or [])) for r in book["bank"]])
    groups = {"transactions":[], "refunds":[], "reserves":[]}
    for i,r in enumerate(book["events"]):
        key = {"refund":"refunds","hold":"reserves","release":"reserves"}.get(r["kind"],"transactions")
        out = groups[key]
        revision = 10 if not seed else 3 + (sum(map(ord,r["id"])) + seed) % 13
        active = dict(r, revision=revision, received=cut, status="posted")
        out.append(active)
        if i % 4 == 0:
            out.append(dict(active, revision=2, date=cut, cents=r["cents"]+17))
        if i % 7 == 0:
            out.append(dict(active, revision=revision+1, received=late, status="void"))
    b = next(row for row in book["batches"] if row["date"] <= cut)
    for i,override in enumerate([dict(status="void"),dict(date=late),dict(received=late)]):
        old = dict(id="correction-"+str(i),batch=b["id"],date=cut,kind="refund",
                   cents=27,revision=1,status="posted",received=cut)
        if i != 2:
            groups["refunds"].append(old)
        groups["refunds"].append(dict(old,revision=2,**override))
    for name, rows in groups.items():
        emit(name,"id batch date kind cents revision received status",rows)
    return files
