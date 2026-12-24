"""Tolerant CSV helpers for the closing exports."""

import csv
import io


def read_table(text):
    """Parse CSV text into a list of dicts keyed by (stripped) header names."""
    if text is None:
        return []
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8-sig")
        except Exception:
            text = bytes(text).decode("latin-1", "replace")
    elif not isinstance(text, str):
        text = str(text)
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        return []
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except Exception:
        return []
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        return []
    header = []
    for cell in rows[0]:
        name = (cell or "").strip()
        if name.startswith("\ufeff"):
            name = name[1:]
        header.append(name)
    out = []
    width = len(header)
    for raw in rows[1:]:
        record = {}
        for index in range(width):
            name = header[index]
            if not name:
                continue
            value = raw[index] if index < len(raw) else ""
            record[name] = (value or "").strip()
        out.append(record)
    return out


def to_int(value, default=0):
    """Best-effort base-ten integer conversion."""
    if value is None:
        return default
    if value.__class__ is int:
        return value
    text = str(value).strip()
    if not text:
        return default
    try:
        return int(text, 10)
    except ValueError:
        pass
    try:
        return int(text)
    except ValueError:
        return default


def split_ids(value):
    """Split a pipe separated ID list; blank means an empty list."""
    if value is None:
        return []
    text = str(value).strip()
    if not text:
        return []
    return [part.strip() for part in text.split("|") if part.strip()]
