"""Two bounded, independent checks. No execution of untrusted code on this host."""
import csv, json, sys
from pathlib import Path
from io import StringIO
from itertools import product


def check_csv():
    import finance_check as fc
    from exports import export
    import judge
    count = 0
    for i, (label,(book,net,closing)) in enumerate(judge.cases()):
        for seed in (i, i+117):
            raw = export(book,seed)
            def data(name):
                reader = csv.reader(StringIO(raw[name+".csv"]))
                names = next(reader)
                return [dict(zip(names,r,strict=True)) for r in reader]
            versions = {}
            cutoff = data("close")[0]["cutoff"]
            for group in ["reserves","transactions","refunds"]:
                for row in data(group):
                    if row["received"] <= cutoff:
                        versions.setdefault(row["id"],{})[int(row["revision"])] = row
            active = [v[max(v)] for v in versions.values()]
            events = [dict(id=r["id"], batch=r["batch"], kind=r["kind"], date=r["date"],
                           cents=int(r["cents"])) for r in active if r["status"]=="posted"]
            bank = [dict(r, cents=int(r["cents"]), eligible=r["eligible"].split("|"),
                         memo=r["memo"].split("|") if r["memo"] else None) for r in data("bank")]
            decoded = dict(events=events,bank=bank,batches=data("batches"),
                           holidays=[r["date"] for r in data("holidays")],cutoff=cutoff,
                           opening={r["merchant"]:int(r["opening"]) for r in data("merchants")})
            n,c,l = fc.rebuild(decoded)
            assert (n,c)==(net,closing), label
            original = judge.books(book)[2]
            assert list(map(fc.canonical,l))==list(map(fc.canonical,original))
            assert fc.policy_value(l) == judge.upper(original)
            for b in decoded["batches"]:
                if b["date"] > cutoff:
                    continue
                rows = [r for r in events if r["batch"]==b["id"] and r["date"]<=cutoff]
                change = sum(r["cents"]*(1 if r["kind"]=="hold" else -1)
                            for r in rows if r["kind"] in ("hold","release"))
                gross = sum(r["cents"]*(1 if r["kind"]=="sale" else -1)
                            for r in rows if r["kind"] in ("sale","refund","fee"))
                assert n[b["id"]] + change == gross
            count += 1
    print("CSV reconstructions, conservation, worlds and bitset optima",count)


def check_editor():
    sys.path.insert(0,str(Path('tasks/notebook-rebase/tests').resolve()))
    import judge
    from scenarios import cell,change,fix
    # A third model uses left/right flanks on a 2-character target.
    # Outside additions and changing another field preserve the target.
    # Invalidating edits always recreate identical text; their timing is decisive.
    base = dict(files={"a":["k"]},cells={"k":cell("xy!")},views={"a":["k"]})
    count = 0
    for stream in product("LRTU", repeat=4):
        events,offsets = [],[0]
        for op in stream:
            i = offsets[-1]
            events.append({"L":change(i,i,"a"), "R":change(i+2,i+2,"b"),
                           "T":change(i,i+2,"xy"),"U":change(i+2,i+3,"!")}[op])
            offsets.append(i+(op=="L"))
        for rev in range(5):
            m = dict(base=base,fixes=[fix("a",5+offsets[rev],2,"z",rev)])
            expected = judge.expect(m,events)
            assert (expected is not None) == ("T" not in stream[rev:])
            if expected:
                assert expected[2]["a",2]==[(2+offsets[-1],4+offsets[-1])]
            count += 1
    print("independent exhaustive short editor histories",count)


if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    (check_editor if sys.argv[1]=="editor" else check_csv)()
