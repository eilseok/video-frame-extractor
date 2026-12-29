"""SRT / WebVTT subtitle parsing.

`parse_subtitles()` accepts SRT or WebVTT text with LF or CRLF line endings,
an optional UTF-8 BOM, comma or dot milliseconds, optional WebVTT cue settings
on the timing line and overlapping cues. Malformed blocks are skipped with a
warning. Cue text is flattened to a single line: markup tags and ASS override
codes are removed and whitespace is collapsed.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .timeparse import parse_timestamp

logger = logging.getLogger(__name__)

_BOM = "\ufeff"
_TIMING_RE = re.compile(
    r"^\s*(?P<start>\d{1,3}:[0-9]{1,2}(?::[0-9]{1,2})?(?:[.,][0-9]{1,3})?)"
    r"\s*-->\s*"
    r"(?P<end>\d{1,3}:[0-9]{1,2}(?::[0-9]{1,2})?(?:[.,][0-9]{1,3})?)"
)
_TAG_RE = re.compile(r"<[^>]+>")
_ASS_RE = re.compile(r"\{\\[^}]*\}")
_WS_RE = re.compile(r"\s+")
_BLOCK_SPLIT_RE = re.compile(r"\n[ \t]*\n+")


@dataclass
class Cue:
    """One subtitle cue."""

    index: int
    start_sec: float
    end_sec: float
    text: str

    @property
    def midpoint(self) -> float:
        """Time of the middle of the cue, in seconds."""
        return (self.start_sec + self.end_sec) / 2.0

    def as_dict(self) -> dict:
        return {
            "startSec": round(self.start_sec, 3),
            "endSec": round(self.end_sec, 3),
            "text": self.text,
        }


def _clean_text(lines: list[str]) -> str:
    text = " ".join(lines)
    text = _TAG_RE.sub(" ", text)
    text = _ASS_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _find_timing_line(lines: list[str]) -> int | None:
    for position, line in enumerate(lines):
        if _TIMING_RE.match(line):
            return position
    return None


def parse_subtitles(text: str | None) -> list[Cue]:
    """Parse SRT or WebVTT text into a list of cues (file order)."""
    if not text or not isinstance(text, str):
        return []
    normalized = text.replace(_BOM, "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = _BLOCK_SPLIT_RE.split(normalized)
    cues: list[Cue] = []
    for block in blocks:
        raw_lines = [line.rstrip() for line in block.strip("\n").split("\n")]
        lines = [line for line in raw_lines if line.strip()]
        if not lines:
            continue
        timing_idx = _find_timing_line(lines)
        first_upper = lines[0].strip().upper()
        if timing_idx is None:
            # WebVTT header, NOTE, STYLE and REGION blocks carry no cue.
            if first_upper.startswith("WEBVTT") or first_upper.startswith("NOTE") or first_upper in ("STYLE", "REGION"):
                continue
            logger.warning("Skipping subtitle block without a timing line: %r", lines[0][:60])
            continue
        match = _TIMING_RE.match(lines[timing_idx])
        assert match is not None  # guaranteed by _find_timing_line
        start = parse_timestamp(match.group("start"))
        end = parse_timestamp(match.group("end"))
        if start is None or end is None:
            logger.warning("Skipping cue with unparsable timestamps: %r", lines[timing_idx][:80])
            continue
        if end < start:
            logger.warning("Skipping cue with end before start: %r", lines[timing_idx][:80])
            continue
        cue_text = _clean_text(lines[timing_idx + 1 :])
        if not cue_text:
            logger.warning("Skipping cue without text at %.3fs", start)
            continue
        cues.append(Cue(index=len(cues) + 1, start_sec=start, end_sec=end, text=cue_text))
    return cues


def cues_in_window(cues: list[Cue], start_sec: float, end_sec: float) -> list[Cue]:
    """Return cues whose midpoint lies inside [start_sec, end_sec] (inclusive)."""
    eps = 1e-6
    return [cue for cue in cues if start_sec - eps <= cue.midpoint <= end_sec + eps]
