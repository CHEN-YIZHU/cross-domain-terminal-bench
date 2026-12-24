"""Entrypoint used by editor clients: ``inkbook.plugin.handle(message)``."""

from .engine import evaluate

_PENDING = None


def handle(message):
    global _PENDING
    kind = message.get("kind")
    if kind == "start":
        _PENDING = {
            "base": message["base"],
            "events": list(message.get("events") or []),
            "fixes": message.get("fixes") or [],
        }
    elif kind == "stale" and _PENDING is not None:
        _PENDING["events"].extend(message.get("events") or [])
    else:
        return {"kind": "reject", "version": 0}
    return evaluate(_PENDING["base"], _PENDING["events"], _PENDING["fixes"])
