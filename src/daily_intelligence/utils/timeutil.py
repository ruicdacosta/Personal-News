"""Time helpers.

Convention: every persisted timestamp is a UTC ISO-8601 string ending in ``Z``.
Local time is only used for scheduling, edition dates and display.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

_ISO_Z = re.compile(r"Z$")
_TIME_OF_DAY = re.compile(r"^(?P<hour>[01]\d|2[0-3]):(?P<minute>[0-5]\d)$")


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` in UTC, rejecting naive datetimes."""
    if value.tzinfo is None:
        raise ValueError("naive datetime is not allowed")
    return value.astimezone(UTC)


def format_utc(value: datetime) -> str:
    """Serialise to ``YYYY-MM-DDTHH:MM:SSZ`` (second precision)."""
    return ensure_utc(value).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 string, tolerating a trailing ``Z``."""
    text = value.strip()
    if _ISO_Z.search(text):
        text = _ISO_Z.sub("+00:00", text)
    parsed = datetime.fromisoformat(text)
    return ensure_utc(parsed)


def parse_feed_datetime(value: str | None) -> datetime | None:
    """Parse the assorted date formats found in RSS and Atom feeds.

    Returns ``None`` when the value is absent or unparseable rather than
    inventing a timestamp.
    """
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return ensure_utc(parsedate_to_datetime(text))
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return parse_utc(text)
    except ValueError:
        return None


def parse_time_of_day(value: str) -> time:
    """Parse ``HH:MM`` into a :class:`datetime.time`."""
    match = _TIME_OF_DAY.match(value.strip())
    if not match:
        raise ValueError(f"expected HH:MM between 00:00 and 23:59, got {value!r}")
    return time(int(match["hour"]), int(match["minute"]))


def local_date_of(instant: datetime, tz: ZoneInfo) -> date:
    """Return the calendar date of ``instant`` in ``tz``."""
    return ensure_utc(instant).astimezone(tz).date()


def at_local_time(day: date, wall_clock: time, tz: ZoneInfo) -> datetime:
    """Resolve a local wall-clock time on ``day`` to an absolute UTC instant.

    ``fold=0`` is used deliberately: on the autumn transition the earlier of the
    two possible instants wins, and on the spring transition the nonexistent
    local time is shifted forward by the tz database rules. Callers must treat
    the result as a *scheduled instant*, not as an exact wall-clock guarantee.
    """
    local = datetime.combine(day, wall_clock, tzinfo=tz)
    return local.astimezone(UTC)


def minutes_between(earlier: datetime, later: datetime) -> float:
    return (ensure_utc(later) - ensure_utc(earlier)).total_seconds() / 60.0


def hours_between(earlier: datetime, later: datetime) -> float:
    return minutes_between(earlier, later) / 60.0


def humanize_age(age: timedelta) -> str:
    """Compact, English, deterministic age label used in the digest."""
    seconds = max(int(age.total_seconds()), 0)
    if seconds < 3600:
        minutes = max(seconds // 60, 1)
        return f"{minutes} min"
    if seconds < 86400:
        return f"{seconds // 3600} h"
    days = seconds // 86400
    return f"{days} d"


def start_of_local_day(instant: datetime, tz: ZoneInfo) -> datetime:
    """UTC instant of local midnight for the day containing ``instant``."""
    return at_local_time(local_date_of(instant, tz), time(0, 0), tz)
