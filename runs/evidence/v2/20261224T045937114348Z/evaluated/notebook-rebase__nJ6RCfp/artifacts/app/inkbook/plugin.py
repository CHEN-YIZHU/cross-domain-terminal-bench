"""Entrypoint used by editor clients."""

from .engine import evaluate
from .tracker import Invalid

_OK = "ok"

_ERRORS = (Invalid, KeyError, IndexError, TypeError, ValueError, AttributeError)


class _Session:
    """One editor batch: the start message plus any stale retry."""

    __slots__ = ("base", "events", "fixes")

    def __init__(self, message):
        self.base = message.get("base")
        self.events = list(message.get("events") or [])
        self.fixes = list(message.get("fixes") or [])

    def reply(self):
        version = len(self.events)
        try:
            kind, edits = evaluate(self.base, self.events, self.fixes)
        except _ERRORS:
            kind, edits = "reject", []
        if kind != _OK:
            return {"kind": "reject", "version": version}
        return {"kind": "submit", "version": version, "edits": edits}


_session = None


def handle(message):
    """Process one editor message and return the protocol reply."""
    global _session
    if not isinstance(message, dict):
        return {"kind": "reject", "version": 0}
    kind = message.get("kind")
    if kind == "start":
        _session = _Session(message)
    elif kind == "stale":
        if _session is None:
            return {"kind": "reject", "version": 0}
        _session.events.extend(list(message.get("events") or []))
    else:
        return {"kind": "reject", "version": 0}
    return _session.reply()
