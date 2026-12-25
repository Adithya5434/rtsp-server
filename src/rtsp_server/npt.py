"""Times in the Range header, such as "npt=12.5-" (RFC 2326 section 3.6)."""
import math
import re

# seconds ("75.5") or hours:minutes:seconds ("0:01:15.5")
TIME = re.compile(r"(?:(\d+):(\d\d?):)?(\d+(?:\.\d*)?)", re.ASCII)


def parse_start(value: str) -> float | None:
    """Where to start, in seconds, or None to carry on from the current position.

    Raises ValueError for a range we do not understand. An end time is ignored.
    """
    unit, _, span = value.split(";")[0].strip().partition("=")
    if unit != "npt" or "-" not in span:
        raise ValueError(f"unsupported range: {value}")
    # ffmpeg and mpv send a negative time when you seek back past the beginning
    if span.startswith("-") and span.endswith("-") and len(span) > 1:
        return 0.0
    start = span.split("-")[0].strip()
    if start in ("", "now"):
        return None
    match = TIME.fullmatch(start)
    if not match:
        raise ValueError(f"bad time: {start}")
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    if not math.isfinite(total):
        raise ValueError(f"bad time: {start}")
    return total
