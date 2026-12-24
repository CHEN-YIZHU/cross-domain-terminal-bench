"""CSV reading helpers for the closing exports."""

import csv
import io


def _parse(text):
    if not text:
        return []
    if text.startswith("\ufeff"):
        text = text[1:]
    stream = io.StringIO(text, newline="")
    rows = []
    reader = csv.DictReader(stream)
    for raw in reader:
        if raw is None:
            continue
        row = {}
        for key, value in raw.items():
            if key is None:
                continue
            name = key.strip()
            if not name:
                continue
            row[name] = "" if value is None else value
        rows.append(row)
    return rows


def table(files, name):
    """Rows of ``<name>.csv`` as lists of dicts with string values."""
    for key in (name + ".csv", name):
        if key in files:
            return _parse(files[key])
    return []
