"""Business-day arithmetic for settlement windows."""

from __future__ import annotations

from datetime import timedelta


def is_business_day(day, holidays):
    if day.weekday() >= 5:
        return False
    return day not in holidays


def next_business_day(day, holidays):
    current = day
    while True:
        current = current + timedelta(days=1)
        if is_business_day(current, holidays):
            return current


def window_end(start, holidays, business_days=2):
    """Date reached after `business_days` business days strictly past start."""
    current = start
    counted = 0
    while counted < business_days:
        current = current + timedelta(days=1)
        if is_business_day(current, holidays):
            counted += 1
    return current
