"""Entrypoint used by editor clients.

The host owns every write: this module can only answer with a rejection or a
proposal of host edits.  ``handle`` accepts the initial batch and the single
possible stale callback that follows a valid proposal.
"""

from copy import deepcopy

from .batch import evaluate

_session = None


def _fresh(message):
    events = message.get("events") or []
    fixes = message.get("fixes") or []
    return {
        "base": deepcopy(message.get("base")),
        "events": [deepcopy(event) for event in events],
        "fixes": deepcopy(fixes),
        "limit": len(events),
    }


def handle(message):
    """Answer a start batch or the editor's follow-up stale callback."""
    global _session
    if not isinstance(message, dict):
        return {"kind": "reject", "version": 0}
    if message.get("kind") == "start" or _session is None:
        _session = _fresh(message)
    else:
        extra = message.get("events") or []
        _session["events"].extend(deepcopy(event) for event in extra)
    session = _session
    try:
        return evaluate(session["base"], session["events"], session["fixes"], session["limit"])
    except Exception:
        return {"kind": "reject", "version": len(session["events"])}
