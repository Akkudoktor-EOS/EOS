"""Tolerant parsing of untrusted numbers and timestamps."""
from datetime import datetime
from math import isfinite


def number(value):
    try:
        result = float(value)
        return result if isfinite(result) and not isinstance(value, bool) else None
    except (TypeError, ValueError, OverflowError):
        return None


def instant(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None
