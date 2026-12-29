"""Timestamp parsing and formatting.

Accepted inputs (case of separators does not matter):

    "90"            -> 90.0 seconds
    "90.5"          -> 90.5 seconds
    "1:30"          -> 90.0 seconds
    "01:30.5"       -> 90.5 seconds
    "00:01:30.500"  -> 90.5 seconds
    "00:01:30,500"  -> 90.5 seconds (comma decimal separator)

Negative values, empty strings, malformed strings and values with seconds or
minutes >= 60 inside a multi-part timestamp return None.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable

_PART_RE = re.compile(r"^\d+(?:[.,]\d+)?$")
_INT_RE = re.compile(r"^\d+$")


def parse_timestamp(value: Any) -> float | None:
    """Parse one timestamp into seconds. Returns None when the value is invalid."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number) or number < 0:
            return None
        return number
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    parts = [part.strip() for part in text.split(":")]
    if len(parts) > 3 or any(not part for part in parts):
        return None
    last = parts[-1]
    if not _PART_RE.match(last):
        return None
    seconds = float(last.replace(",", "."))
    if len(parts) == 1:
        return seconds
    if seconds >= 60.0:
        return None
    if len(parts) == 2:
        if not _INT_RE.match(parts[0]):
            return None
        return int(parts[0]) * 60 + seconds
    if not _INT_RE.match(parts[0]) or not _INT_RE.match(parts[1]):
        return None
    minutes = int(parts[1])
    if minutes >= 60:
        return None
    return int(parts[0]) * 3600 + minutes * 60 + seconds


def format_timestamp(seconds: float | int | None) -> str:
    """Format seconds as HH:MM:SS.mmm (milliseconds rounded to the nearest 1 ms)."""
    try:
        value = float(seconds)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value) or value < 0:
        value = 0.0
    total_ms = int(round(value * 1000.0))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def format_key_timestamp(seconds: float | int | None) -> str:
    """Format seconds as HH-MM-SS.mmm, safe for storage keys and file names."""
    return format_timestamp(seconds).replace(":", "-")


def parse_timestamps(values: Iterable[Any]) -> tuple[list[float], list[str]]:
    """Parse a list of raw timestamps.

    Returns (seconds_list, invalid_raw_values). Order is preserved.
    """
    parsed: list[float] = []
    invalid: list[str] = []
    for raw in values or []:
        seconds = parse_timestamp(raw)
        if seconds is None:
            invalid.append(str(raw))
        else:
            parsed.append(seconds)
    return parsed, invalid
