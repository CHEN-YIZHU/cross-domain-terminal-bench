from copy import deepcopy

from inkbook.plugin import handle
from workbench import virtual

state = {
    "files": {"q.md": ["k"]},
    "cells": {
        "k": dict(body="SELECT price, price FROM orders;", pad=2, eol="\r\n", lead="Order totals")
    },
    "views": {"report": ["k"]},
}
raw = virtual(state, "report").encode()
i = raw.rindex(b"price")
j = raw.index(b"orders")
fix = dict(view="report", write=[i, i + 5], reads=[[j, j + 6]], text="net_price")
for a, b, want in [(7, 14, "submit"), (12, 19, "reject")]:
    event = dict(op="splice", cell="k", start=[0, a], end=[0, b], text="")
    msg = dict(kind="start", base=deepcopy(state), events=[event], fixes=[deepcopy(fix)])
    print("expected", want, "got", handle(msg))
    if want == "submit":
        more = dict(op="style", cell="k", lead="Moved", pad=5, eol="\n")
        print(
            "after stale expect version 2, raw start [2,12]",
            handle(dict(kind="stale", events=[more])),
        )
