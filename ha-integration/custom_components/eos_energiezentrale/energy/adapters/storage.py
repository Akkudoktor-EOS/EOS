"""Atomic JSON files in the integration's storage directory."""
import json


def save_json(path, value):
    """Write a sibling temporary file first, so a crash never leaves a half-written file."""
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    pending.replace(path)
