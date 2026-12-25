"""Shared rules for optional native evidence used to admit cache entries."""

import hashlib
import json
from pathlib import Path

from pdftrans.translators.validation import unique_fields

MAX_FILE = 16 << 20
BAD_DATA = (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError)


def digest(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


def read_json(path: Path):
    if path.stat().st_size > MAX_FILE:
        raise ValueError("Oversized tracking file")
    return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
