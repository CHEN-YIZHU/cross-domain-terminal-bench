"""Deterministic incident families. Labels never cross the data boundary."""

from copy import deepcopy
from random import Random


def point(s, n):
    prefix = s[:n].split("\n")
    return [len(prefix) - 1, sum(1 + (ord(c) > 65535) for c in prefix[-1])]


def incident(mode, seed, late=False):
    rng = Random(741 + seed)
    symbol = rng.choice(["price", "amount", "sum_net", "值", "p🙂x", "e\u0301uro"])
    table = rng.choice(["orders", "帳簿", "M🙂"])
    prefix = rng.choice(
        ["SELECT ", "-- red\r".replace("\r", "\n") + "SELECT /*甲🙂*/ ", "SELECT /*e\u0301*/ "]
    )
    body = prefix + symbol + ", " + symbol + " FROM " + table + ";\n-- end"
    start = len(prefix) + len(symbol) + 2
    end = start + len(symbol)
    source, context, spare, twin = [str(i) for i in rng.sample(range(101, 980), 4)]

    def cell(text):
        return dict(
            body=text,
            pad=rng.randrange(4),
            lead="Notes 🙂: " + str(rng.random())[:5],
            eol=rng.choice(["\r\n", "\n"]),
        )

    base = {
        "files": {"a.md": [twin, source], "b.md": [context, spare]},
        "cells": {
            source: cell(body),
            context: cell("USE finance;\nSELECT country;"),
            spare: cell("SELECT day FROM ledger;"),
            twin: cell(body),
        },
        "views": {"q": [context, source], "ledger": [spare], "other": [twin]},
    }
    if mode in ("same", "conflict", "unselected", "stale_alias"):
        base["views"]["peer"] = [source]

    def span(view, key, pos, length):
        left = ""
        for k in base["views"][view]:
            left += "-- " + k + "\n"
            if k == key:
                s = base["cells"][k]["body"]
                return [len((left + s[:n]).encode()) for n in (pos, pos + length)]
            left += base["cells"][k]["body"] + "\n"
        raise AssertionError("generator scope")

    def target(view, pos, length, value):
        return dict(
            view=view,
            write=span(view, source, pos, length),
            text=value,
            reads=[span(view, source, body.index(table), len(table))],
        )

    val = rng.choice(["net_" + symbol, "税后", "new🙂"])
    if mode.startswith("first_"):
        start = len(prefix)
        end = start + len(symbol)
    main = target("q", start, len(symbol), val)
    main["reads"].append(span("q", context, 4, 7))
    fixes = [main, dict(view="ledger", write=span("ledger", spare, 7, 3), text="dt", reads=[])]
    events = []

    def change(at, to, repl, key=source, s=body):
        events.append(dict(op="splice", cell=key, start=point(s, at), end=point(s, to), text=repl))

    def view(name, ids):
        events.append(dict(op="view", view=name, cells=ids))

    def move():
        events.append(dict(op="move", cell=source, file="b.md", index=1))
        events.append(dict(op="style", cell=source, lead="Changed!", pad=5, eol="\r\n"))

    if mode in ("left", "first_left", "stale_alias"):
        change(len(prefix), len(prefix) + len(symbol) + 2, "")
    elif mode in ("right", "first_right"):
        change(len(prefix) + len(symbol), len(prefix) + len(symbol) * 2 + 2, "")
    elif mode == "guard":
        p = body.index(table)
        change(p, p + len(table), "tmp")
        change(p, p + 3, table, s=body[:p] + "tmp" + body[p + len(table) :])
    elif mode == "rewrite":
        change(start, end, symbol)
    elif mode == "read_other":
        change(4, 11, "crm", context, base["cells"][context]["body"])
    elif mode == "inside":
        if len(symbol) > 1:
            change(start + 1, start + 1, "!")
            change(start + 1, start + 2, "", s=body[: start + 1] + "!" + body[start + 1 :])
        else:
            change(start, end, "x")
    elif mode == "boundaries":
        change(end, end, " /*after*/")
        change(start, start, "/*before*/\n")
    elif mode == "reflow":
        change(0, 0, "-- draft🙂\n")
        change(0, 4, "-- status", s="-- draft🙂\n" + body)
        move()
    elif mode == "move":
        move()
    elif mode == "unrelated":
        change(0, len(prefix), "SELECT /*界*/\n")
        view("other", [twin, context])
    elif mode == "remove":
        events.append(dict(op="drop", cell=source))
    elif mode == "detach":
        view("q", [context])
        view("q", [context, source])
    elif mode == "alias":
        view("new", [source])
    elif mode == "alias_gone":
        view("new", [source])
        view("new", [])
    elif mode == "overlap":
        fixes.append(target("q", start, end - start + 2, "clash"))
    elif mode == "same_cell":
        fixes.append(target("q", len(prefix), len(symbol), "other_column"))
        move()
    elif mode == "adjacent":
        fixes.append(target("q", end, 1, "  "))
    elif mode == "duplicate":
        fixes.append(deepcopy(main))
    elif mode == "bad_byte":
        main["reads"].append([0, 1])
    elif mode == "mid_utf8":
        key = context
        base["cells"][key]["body"] += "🙂"
        # Keep the protected write valid after changing a preceding body.
        main["write"] = span("q", source, start, len(symbol))
        main["reads"][0] = span("q", source, body.index(table), len(table))
        x, y = span("q", key, len(base["cells"][key]["body"]) - 1, 1)
        main["reads"].append([x + 1, y])
    elif mode == "multiline":
        main["write"] = span("q", source, start, len(body) - start)
    elif mode == "outside":
        main["write"][1] += 99999
    elif mode == "empty":
        main["reads"] = [[main["write"][0]] * 2]
    elif mode == "reverse":
        view("q", [source, context])
    elif mode not in ("single", "same", "conflict", "unselected"):
        raise AssertionError(mode)
    if mode in ("same", "conflict", "stale_alias"):
        fixes.append(target("peer", start, len(symbol), val if mode != "conflict" else "gross"))
    if mode == "stale_alias":
        view("late", [source])
    rng.shuffle(fixes)
    split = (len(events) - 1 if mode == "stale_alias" else 0) if late else len(events)
    return dict(kind="start", base=base, events=events[:split], fixes=fixes), events[split:]


def legacy():
    good = "single left first_right boundaries reflow move unrelated same duplicate same_cell adjacent alias_gone reverse".split()
    bad = "right first_left guard rewrite inside read_other remove detach conflict unselected alias overlap bad_byte mid_utf8 multiline outside empty".split()
    delayed = "move left right guard read_other alias stale_alias reflow boundaries detach".split()
    i = 0
    for rep in range(2):
        for mode in good + bad + delayed:
            is_late = i % 40 >= 30
            msg, more = incident(mode, 1000 * rep + i, is_late)
            yield f"{mode}/{rep}/{'commit' if is_late else 'start'}", msg, more, mode in good
            i += 1
    for j in range(18):
        yield "chain-" + str(j), *cross_file(j)

    # Distinguish history from snapshots with the *same* base, IDs and request.
    for mode in ("left", "right"):
        yield "twin-" + mode, *incident(mode, 4260), mode == "left"

    cell = dict(body="SELECT gross, tax", lead="Totals", pad=1, eol="\r\n")
    base = dict(files={"order.md": ["k"]}, cells={"k": cell}, views={"totals": ["k"]})
    gross = dict(view="totals", write=[12, 17], text="net", reads=[])
    tax = dict(view="totals", write=[19, 22], text="vat", reads=[])
    # Both diagnostics depend on the same pre-commit state.
    batch = [dict(gross, reads=[tax["write"]]), dict(tax, reads=[gross["write"]])]
    msg = dict(kind="start", base=base, fixes=batch, events=[])
    yield "simultaneous-reads", deepcopy(msg), [], True
    noop = dict(op="splice", cell="k", start=[0, 9], end=[0, 9], text="")
    yield "empty-splice", dict(msg, fixes=[gross], events=[noop]), [], True
    clash = [gross, dict(gross, text="discounted")]
    yield "same-view-conflict", dict(msg, fixes=clash), [], False

    # Hold base and view operation fixed. Vary only declared dependency and timing.
    for op in ("view", "drop"):
        for reads in (False, True):
            for retry in (False, True):
                msg, _ = incident("single", 7631)
                context, target = msg["base"]["views"]["q"]
                if not reads:
                    next(f for f in msg["fixes"] if f["view"] == "q")["reads"].pop()
                edit = (dict(op=op, view="q", cells=[target]) if op == "view"
                        else dict(op=op, cell=context))
                if not retry:
                    msg["events"].append(edit)
                label = f"scope-{op}-read{int(reads)}-retry{int(retry)}"
                yield label, msg, [edit] if retry else [], not reads


def cross_file(seed):
    """Shared target, a second independent target, real multiline splice chains."""
    rng = Random(seed * 3571)
    names = ["query-" + str(n) for n in rng.sample(range(100000), 8)]
    a, b, c, doc, qa, qb, qc, extra = names
    x = "cost_" + str(rng.randrange(9999))
    y = "tax_" + str(rng.randrange(9999))
    text = "SELECT '🙂', " + x + "\nFROM " + y + " AS t\n-- raw " + x
    source = text.index(x)
    guard = text.index(y)

    def part(body):
        return dict(
            lead="📘 " + doc, body=body, eol=rng.choice(["\n", "\r\n"]), pad=rng.randint(0, 6)
        )

    state = dict(
        files={"文档.md": [a, b], doc: [c]},
        cells={a: part(text), b: part("USE xyz;"), c: part(text)},
        views={qa: [a, b], qb: [b, a], qc: [c]},
    )

    def span(v, key, pos, word):
        prefix = ""
        for k in state["views"][v]:
            prefix += "-- " + k + "\n"
            if k == key:
                n = len((prefix + state["cells"][k]["body"][:pos]).encode())
                return [n, n + len(word.encode())]
            prefix += state["cells"][k]["body"] + "\n"

    fixes = [
        dict(
            view=v,
            write=span(v, a, source, x),
            text="sum_" + x,
            reads=[span(v, a, guard, y), span(v, b, 4, "xyz")],
        )
        for v in (qa, qb)
    ]
    fixes.append(dict(view=qc, write=span(qc, c, text.rindex(x), x), text="cost", reads=[]))
    edits = []
    actual = text
    for i in range(rng.randint(3, 10)):
        where = actual.index(x)
        s = rng.choice(["\n/* shifted */", "/*🙂*/", "/*e\u0301*/\n", "\n\n"])
        edits.append(
            dict(op="splice", cell=a, start=point(actual, 0), end=point(actual, where), text=s)
        )
        actual = s + actual[where:]
    edits.append(dict(op="move", cell=b, file=doc, index=0))
    edits.append(dict(op="style", cell=a, lead="After 📝", eol="\r\n", pad=rng.randrange(8)))
    mode = seed % 6
    if mode == 0:
        more = [dict(op="view", view=extra, cells=[c])]
    elif mode == 1:
        more = [dict(op="view", view=extra, cells=[b])]
    elif mode == 2:
        more = [dict(op="move", cell=c, file="文档.md", index=0)]
    elif mode == 3:
        more = [dict(op="splice", cell=b, start=[0, 4], end=[0, 7], text="xyz")]
    elif mode == 4:
        p = actual.index(y)
        more = [
            dict(op="splice", cell=a, start=point(actual, p), end=point(actual, p + 1), text=y[0])
        ]
    else:
        more = [dict(op="splice", cell=c, start=[0, 0], end=[1, 0], text="-- deferred\n\n")]
    return dict(kind="start", base=state, events=edits, fixes=fixes), more, mode in (1, 2, 5)


def cases():
    yield from legacy()
    yield from authorizations()
    yield from epochs()
    yield from portfolios()


def cell(body):
    return dict(body=body, lead="Revenue", pad=2, eol="\r\n")


def fix(view, at, size, value, revision=0, reads=None):
    return dict(view=view, write=[at,at+size], text=value, revision=revision, reads=reads or [])


def change(a, b, text):
    return dict(op="splice", cell="k", start=[0,a], end=[0,b], text=text)


def authorizations():
    base = dict(files={"a.md":["k"]}, cells={"k":cell("SELECT price, tax")}, views={"a":["k"],"b":["k"]})
    x, y = fix("a",12,5,"net"), fix("b",19,3,"vat")
    for mask in range(4):
        changes = [x,y]
        if mask & 1:
            changes.append(dict(x,view="b"))
        if mask & 2:
            changes.append(dict(y,view="a"))
        yield f"consent-{mask}", dict(kind="start",base=base,events=[],fixes=changes),[],mask==3
    for order in [0,1]:
        for rewrite in [0,1]:
            batch = [x,dict(x,reads=[[19,22]])]
            if order:
                batch.reverse()
            ev = change(14,17,"tax") if rewrite else change(14,14," ")
            yield f"coalesce-{order}-{rewrite}",dict(kind="start",base=dict(base,views={"a":["k"]}),
                    events=[],fixes=batch),[ev],not rewrite


def epochs():
    base = dict(files={"old.md":["k","u"],"new.md":["v"]},
                cells=dict(k=cell("SELECT price, tax"),u=cell("USE db"),v=cell("SELECT cost")),
                views={"a":["k"],"b":["k"],"c":["v"]})
    # Independent handwritten UTF-8 offsets. The two views inspect the same
    # physical target on opposite sides of a prefix insertion.
    shift = change(0,0,"🙂 ")
    a = fix("a",12,5,"net")
    b = fix("b",17,5,"net",1,[[24,27]])
    c = fix("c",12,4,"subtotal",1)
    move = dict(op="move",cell="k",file="new.md",index=0)
    style = dict(op="style",cell="k",pad=5,eol="\n",lead="New")
    def link(v,keys):
        return dict(op="view",view=v,cells=keys)
    modes = [
        ("both",[move,style],True),
        ("new-consumer",[link("z",["k"])],False),
        ("short-consumer",[link("z",["k"]),link("z",[])],True),
        ("detach",[link("b",[]),link("b",["k"])],False),
        ("read",[change(17,20,"tax")],False),
        ("boundary",[change(10,10,"(🙂)")],True),
        ("newlines",[change(10,10,"\n "),move,style],True),
        ("cut",[change(11,11,"!"),change(11,12,"")],False),
        ("unrelated",[dict(op="drop",cell="u")],True),
        ("reorder",[link("a",["u","k"])],True),
    ]
    for label,extra,ok in modes:
        for retry in [False,True]:
            msg = dict(kind="start",base=base,events=[shift]+([] if retry else extra),fixes=[b,c,a])
            yield f"epochs-{label}-{int(retry)}",msg,extra if retry else [],ok
    # Characters inserted before a new diagnostic have their own identities.
    for mode in ("fresh","overwrite","offset","clash","short","predate","newview","restored"):
        history = [change(7,12,"price")]
        left = dict(a,revision=1)
        right = dict(left,view="b")
        if mode=="overwrite":
            history.append(history[0])
        if mode=="offset":
            history.append(shift)
            right = dict(b,revision=2,write=[18,22])
        if mode=="clash":
            right["text"]="cost"
        if mode=="short":
            right["write"]=[12,16]
        if mode=="predate":
            left["revision"]=0
        if mode in ("newview","restored"):
            history += [link("b",[]),link("fresh" if mode=="newview" else "b",["k"])]
            right = dict(right,view=history[-1]["view"],revision=3)
        yield "created-"+mode,dict(kind="start",base=base,events=history,fixes=[left,right]),[],mode in ("fresh","newview","restored")
    # A later view has a different order and sees an additional read-only source.
    for touch in [False,True]:
        history = [link("b",["u","k"]),change(0,0,"🙂 ")]
        late = dict(b,revision=2,write=[29,34],reads=[[9,11]])
        key = dict(op="splice",cell="u",start=[0,4],end=[0,6],text="db")
        yield "read-map-"+str(touch),dict(kind="start",base=base,events=history,fixes=[late,a]),[key if touch else move],not touch


def portfolios():
    # All 8 clients receive their lint after a different number of changes.
    for size in (3,8):
        for fail in ("ok","lost","missing","stale"):
            base = dict(files={},cells={},views={})
            fixes,events=[],[]
            for i in range(size):
                k = "k"+str(i)
                base["files"][k+".md"]=[k]
                base["cells"][k]=cell("SELECT gross, tax\n"+"-- notes\n"*60)
                for v in ["audit"+str(i),"report"+str(i)]:
                    base["views"][v]=[k]
                    pos = 13 if v.startswith("audit") else 17
                    tick = len(events)
                    fixes.extend([fix(v,pos,5,"net",tick),fix(v,pos+7,3,"vat",tick)])
                    if v.startswith("audit"):
                        events.append(dict(change(0,0,"/*x*/"),cell=k,text="    "))
                events.extend([dict(change(0,0,"--\n"),cell=k),
                               dict(op="style",cell=k,pad=i,eol="\n",lead="Cost")])
            more = [dict(op="move",cell="k0",file="k1.md",index=1)]
            if fail=="lost":
                more.append(dict(op="splice",cell="k1",start=[1,11],end=[1,16],text="gross"))
            if fail=="missing":
                fixes.pop()
                more=[]
            if fail=="stale":
                more.append(dict(op="view",view="external",cells=["k0"]))
            yield f"portfolio-{size}-{fail}",dict(kind="start",base=base,events=events,fixes=fixes[::-1]),more,fail=="ok"
