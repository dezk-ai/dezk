"""One rule for a person's time zone name, shared by the page, the publisher and the runtime.

A zone is an IANA name the host's zoneinfo database knows, at most 64 bytes.
Anything else is treated as unknown, never as an error that stops a turn: a
wrong zone loses a reminder's hour, an unknown one falls back to the host's.
"""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONE_LIMIT = 64


def zone_name(value):
    """The validated IANA name, or None when the value is missing or unknown."""
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > ZONE_LIMIT:
        return None
    if any(ord(c) < 33 or ord(c) > 126 for c in value) or ".." in value or value.startswith("/"):
        return None
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return value


def zone(value):
    """The ZoneInfo for a validated name, or None."""
    name = zone_name(value)
    return ZoneInfo(name) if name is not None else None
