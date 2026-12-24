"""Legacy first-match repair. Incident report and demo are in this workspace."""

import workbench as wb


def handle(message):
    if message["kind"] != "start":
        return {"kind": "reject", "version": 0}
    base = message["base"]
    current = wb.replay(base, message["events"])
    v = len(message["events"])
    edits = []
    for fix in message["fixes"]:
        a, b = fix["write"]
        term = wb.virtual(base, fix["view"]).encode()[a:b].decode()
        for key, cell in current["cells"].items():
            at = cell["body"].find(term)
            if at >= 0:
                file, p = wb.locate(current, key, at)
                _, q = wb.locate(current, key, at + len(term))
                edits.append(dict(file=file, start=p, end=q, text=fix["text"]))
                break
        else:
            return dict(kind="reject", version=v)
    return dict(kind="submit", edits=edits, version=v)
