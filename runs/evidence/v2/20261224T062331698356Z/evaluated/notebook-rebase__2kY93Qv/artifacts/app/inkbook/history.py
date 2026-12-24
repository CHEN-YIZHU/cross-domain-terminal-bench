"""Replay a batch and keep the coordinate facts we need later."""

from copy import deepcopy

from . import wb


def snapshot(state):
    """Copy a state cheaply: bodies are immutable strings and are shared."""
    cells = {}
    for key, cell in state["cells"].items():
        cells[key] = {
            "lead": cell["lead"],
            "pad": cell["pad"],
            "eol": cell["eol"],
            "body": cell["body"],
        }
    files = {name: tuple(ids) for name, ids in state["files"].items()}
    views = {name: tuple(ids) for name, ids in state["views"].items()}
    return {
        "files": files,
        "cells": cells,
        "views": views,
        "view_sets": {name: frozenset(ids) for name, ids in views.items()},
    }


def build(base, events):
    """Return ``(snapshots, infos)``.

    ``snapshots[i]`` is the document after exactly the first ``i`` events and
    ``infos[i]`` describes the event that turns ``snapshots[i]`` into
    ``snapshots[i + 1]`` using code point coordinates of ``snapshots[i]``.
    """
    current = deepcopy(base)
    snaps = [snapshot(current)]
    infos = []
    for event in events:
        op = event["op"]
        if op == "splice":
            body = current["cells"][event["cell"]]["body"]
            start = wb.offset(body, event["start"])
            end = wb.offset(body, event["end"])
            text = event["text"]
            # A zero-width splice of empty text replaces nothing, so it cannot
            # disturb any protected characters; every other splice can.
            quiet = start == end and not text
            infos.append(
                ("splice", event["cell"], start, end, len(text) - (end - start), quiet)
            )
        elif op == "drop":
            infos.append(("drop", event["cell"], 0, 0, 0, False))
        else:
            infos.append((op, None, 0, 0, 0, False))
        wb.apply(current, event)
        snaps.append(snapshot(current))
    return snaps, infos
