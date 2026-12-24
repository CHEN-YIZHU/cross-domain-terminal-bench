"""CSV and date helpers shared by the closing pipeline."""
import csv
import io
from datetime import date


def normalize(files):
    """Map basenames to CSV text so lookups work for any key style."""
    out = {}
    for key, value in files.items():
        if not isinstance(key, str):
            continue
        base = key.replace('\\', '/').rsplit('/', 1)[-1]
        if not base:
            continue
        if isinstance(value, bytes):
            value = value.decode('utf-8', 'replace')
        out.setdefault(base, value)
        if not base.lower().endswith('.csv'):
            out.setdefault(base + '.csv', value)
    return out


def table(files, name):
    """Return the rows of one export as dicts of stripped strings."""
    text = files.get(name)
    if not text:
        return []
    if text.startswith('\ufeff'):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text, newline=''))
    rows = []
    for raw in reader:
        if raw is None:
            continue
        row = {}
        for key, value in raw.items():
            if key is None:
                continue
            if isinstance(value, list):
                value = ','.join(value)
            row[key.strip()] = (value or '').strip()
        if any(row.values()):
            rows.append(row)
    return rows


def parse_date(text):
    return date.fromisoformat(text.strip())


def parse_int(text):
    return int(text.strip())


def maybe_int(text):
    if text is None:
        return None
    text = text.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None
