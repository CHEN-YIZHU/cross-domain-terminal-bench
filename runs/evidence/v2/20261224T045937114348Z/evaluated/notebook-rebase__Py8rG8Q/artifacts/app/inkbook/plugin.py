"""Entrypoint used by editor clients.

The host speaks one of two messages through this callback:

* ``start`` carries the base state, the initial user events and the fixes.
* ``stale`` carries extra user events interposed after a valid proposal.

Both re-evaluate the original fixes against the full history, so a stale
callback never forgets the diagnostics it was asked to satisfy.
"""

from .engine import evaluate

_session = None


def _fallback_version(message):
    events = message.get("events") if isinstance(message, dict) else None
    return len(events) if isinstance(events, list) else 0


def handle(message):
    global _session
    if not isinstance(message, dict):
        return {"kind": "reject", "version": 0}

    kind = message.get("kind")

    if kind == "start":
        events = message.get("events", [])
        if not isinstance(events, list):
            events = []
        _session = {
            "base": message.get("base"),
            "events": list(events),
            "fixes": message.get("fixes", []),
        }
    elif kind == "stale":
        if _session is None:
            return {"kind": "reject", "version": _fallback_version(message)}
        extra = message.get("events", [])
        if isinstance(extra, list):
            _session["events"].extend(extra)
        elif extra:
            _session["events"].append(extra)
    else:
        if _session is None:
            return {"kind": "reject", "version": 0}
        return {"kind": "reject", "version": len(_session["events"])}

    return evaluate(_session["base"], _session["events"], _session["fixes"])
