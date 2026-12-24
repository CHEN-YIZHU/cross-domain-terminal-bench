"""Entrypoint used by editor clients."""
from .history import snapshot
from .projection import lookup
from .transaction import submit

def handle(message):
    global pending
    if message["kind"] == "start":
        pending = message
    else:
        pending["events"].extend(message["events"])
    version = len(pending["events"])
    live = snapshot(pending)
    edits = []
    for fix in pending["fixes"]:
        edit = lookup(pending["base"], live, fix)
        if edit:
            edits.append(edit)
    return submit(version, edits)
