"""CSV table reading helpers for the settlement exports."""

import csv
from io import StringIO


def _get_text(files, stem):
    if files is None:
        return ""
    for key in (stem + ".csv", stem):
        if key in files:
            text = files[key]
            return "" if text is None else text
    target = (stem + ".csv").lower()
    for key in files:
        if not isinstance(key, str):
            continue
        base = key.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base == target:
            text = files[key]
            return "" if text is None else text
    return ""


def read_table(files, stem):
    """Parse one CSV export into a list of dicts keyed by stripped header names."""
    text = _get_text(files, stem)
    if not text:
        return []
    if text.startswith("\ufeff"):
        text = text[1:]
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.DictReader(StringIO(text))
    rows = []
    for raw in reader:
        if raw is None:
            continue
        row = {}
        nonempty = False
        for key, value in raw.items():
            if key is None:
                continue
            name = key.strip()
            if isinstance(value, list):
                value = ",".join(value)
            val = "" if value is None else value.strip()
            row[name] = val
            if val != "":
                nonempty = True
        if nonempty:
            rows.append(row)
    return rows
