"""Entrypoint used by editor clients: ``inkbook.plugin.handle(message)``."""

from .core import evaluate

_pending = None


def handle(message):
    """Answer one start / stale callback from the trusted host."""
    global _pending
    try:
        kind = message.get("kind")
        if kind == "start":
            _pending = {
                "base": message["base"],
                "events": list(message["events"]),
                "fixes": list(message["fixes"]),
            }
        elif kind == "stale":
            events = message.get("events") or []
            if _pending is None:
                _pending = {"base": {"files": {}, "cells": {}, "views": {}},
                            "events": [], "fixes": []}
            _pending["events"].extend(events)
        else:
            return {"kind": "reject", "version": 0}
        version = len(_pending["events"])
        return evaluate(_pending["base"], _pending["events"], _pending["fixes"], version)
    except Exception:
        try:
            return {"kind": "reject", "version": len(_pending["events"])}
        except Exception:
            return {"kind": "reject", "version": 0}
