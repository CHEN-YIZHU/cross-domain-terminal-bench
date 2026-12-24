"""Entrypoint used by editor clients.

The host owns all writes: this module only answers one ``start`` callback and
its optional ``stale`` follow up with a batch proposal or a rejection.
"""

from copy import deepcopy

from . import resolver

_SESSION = {}


def handle(message):
    """Answer one host callback and return a plain JSON reply."""

    if not isinstance(message, dict):
        return _reply(0, None)
    kind = message.get("kind")
    try:
        if kind == "start":
            _begin(message)
            return _propose()
        if "base" in message:
            _begin(message)
            return _propose()
        return _continue(message)
    except Exception:  # pragma: no cover - defensive, never crash the host
        return _reply(_version(), None)


def _begin(message):
    """Open a batch from the first callback the host sends."""

    _SESSION.clear()
    _SESSION["base"] = deepcopy(message["base"])
    _SESSION["events"] = [deepcopy(event) for event in message.get("events", [])]
    _SESSION["fixes"] = deepcopy(message.get("fixes", []))
    _SESSION["horizon"] = len(_SESSION["events"])


def _continue(message):
    """Extend an open batch with the events the host interposed."""

    if "horizon" not in _SESSION:
        return _reply(0, None)
    if "events" not in message:
        return _propose()
    _SESSION["events"].extend(deepcopy(event) for event in message["events"])
    return _propose()


def _version():
    return len(_SESSION.get("events", []))


def _propose():
    edits = resolver.analyze(
        _SESSION["base"],
        _SESSION["events"],
        _SESSION["fixes"],
        _SESSION["horizon"],
    )
    return _reply(_version(), edits)


def _reply(version, edits):
    if not edits:
        return dict(kind="reject", version=version)
    return dict(kind="submit", version=version, edits=edits)
