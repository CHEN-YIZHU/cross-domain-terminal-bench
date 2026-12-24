"""Parsing helpers for the raw CSV exports."""

import csv
import io


def _drop_bom(text):
    if text and text[0] == "\ufeff":
        return text[1:]
    return text


def table(text):
    """Parse CSV text into a list of dicts keyed by header name.

    Tolerates CRLF, blank padding lines, a leading BOM and short rows.
    """
    text = _drop_bom(text or "")
    if not text.strip():
        return []
    records = []
    header = None
    for row in csv.reader(io.StringIO(text)):
        if header is None:
            if not any(cell.strip() for cell in row):
                continue
            header = [cell.strip() for cell in row]
            continue
        if not row or not any(cell.strip() for cell in row):
            continue
        record = {}
        for index, name in enumerate(header):
            if not name:
                continue
            record[name] = row[index].strip() if index < len(row) else ""
        records.append(record)
    return records
