"""Snapshot replay and span geometry helpers.

All geometry is derived through :mod:`workbench`, so the plugin and the host
agree about rendered Markdown, UTF-16 columns and UTF-8 byte spans.  Nothing
in this module mutates a snapshot owned by the caller.
"""

from copy import deepcopy

import workbench


def is_int(value):
    """True for JSON integers (booleans and floats are not integers)."""

    return isinstance(value, int) and not isinstance(value, bool)


def char_at_byte(body, byte_offset):
    """UTF-8 byte offset inside ``body`` -> code point offset, or ``None``."""

    block = body.encode("utf-8")
    if byte_offset < 0 or byte_offset > len(block):
        return None
    if byte_offset != len(block) and (block[byte_offset] & 0xC0) == 0x80:
        return None
    return len(block[:byte_offset].decode("utf-8"))


def segments(state, view):
    """Physical body segments of ``view`` in lint-text byte order.

    Each entry is ``(cell_id, start, end)`` covering the body bytes of one
    cell occurrence inside the view's lint text.
    """

    rows = []
    cursor = 0
    for cell_id in state["views"][view]:
        body = state["cells"][cell_id]["body"]
        start = cursor + 4 + len(cell_id.encode("utf-8"))
        end = start + len(body.encode("utf-8"))
        rows.append((cell_id, start, end))
        cursor = end + 1  # newline closing the cell block
    return rows


def segment_at(state, view, offset):
    """Segment holding the lint byte at ``offset``, or ``None``."""

    for row in segments(state, view):
        if row[1] <= offset < row[2]:
            return row
    return None


def token_of(body, start, end):
    """Text of the body range ``[start, end)`` when it stays on one line."""

    if start < 0 or end > len(body) or start >= end:
        return None
    if body.find("\n", start, end) != -1:
        return None
    return body[start:end]


def effect(state_before, event):
    """Geometry of one user event, measured on the state just before it."""

    kind = event["op"]
    if kind == "splice":
        cell_id = event["cell"]
        body = state_before["cells"][cell_id]["body"]
        return {
            "op": "splice",
            "cell": cell_id,
            "start": workbench.offset(body, event["start"]),
            "end": workbench.offset(body, event["end"]),
            "inserted": len(event["text"]),
        }
    if kind == "view":
        return {"op": "view", "view": event["view"], "cells": list(event["cells"])}
    if kind == "drop":
        return {"op": "drop", "cell": event["cell"]}
    return {"op": kind}


def snapshot(state):
    """A private copy of a host snapshot."""

    return deepcopy(state)


def bodies_after(state, writes):
    """Copy ``state`` with every physical write applied to its cell body.

    ``writes`` maps ``(cell_id, start, end)`` to replacement text, in code
    point offsets of that cell body.  Returns ``None`` for impossible ranges.
    """

    updated = snapshot(state)
    grouped = {}
    for (cell_id, start, end), text in writes.items():
        grouped.setdefault(cell_id, []).append((start, end, text))
    for cell_id, spans in grouped.items():
        body = updated["cells"][cell_id]["body"]
        for start, end, text in sorted(spans, reverse=True):
            if start < 0 or end > len(body) or start >= end:
                return None
            body = body[:start] + text + body[end:]
        updated["cells"][cell_id]["body"] = body
    return updated
