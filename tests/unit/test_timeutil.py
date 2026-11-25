"""Timestamp and DST behaviour."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from daily_intelligence.utils.timeutil import (
    at_local_time,
    format_utc,
    humanize_age,
    local_date_of,
    parse_feed_datetime,
    parse_time_of_day,
    parse_utc,
    start_of_local_day,
)

LISBON = ZoneInfo("Europe/Lisbon")


def test_format_and_parse_round_trip() -> None:
    instant = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)
    assert format_utc(instant) == "2026-11-25T07:00:00Z"
    assert parse_utc("2026-11-25T07:00:00Z") == instant
    assert parse_utc("2026-11-25T08:00:00+01:00") == instant


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValueError):
        format_utc(datetime(2026, 11, 25, 7, 0))  # noqa: DTZ001 - naive on purpose


def test_parse_feed_datetime_accepts_rfc822_and_iso() -> None:
    assert parse_feed_datetime("Wed, 25 Nov 2026 07:00:00 GMT") == datetime(
        2026, 11, 25, 7, 0, tzinfo=UTC
    )
    assert parse_feed_datetime("Wed, 25 Nov 2026 08:00:00 +0100") == datetime(
        2026, 11, 25, 7, 0, tzinfo=UTC
    )
    assert parse_feed_datetime("2026-11-25T07:00:00Z") == datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def test_parse_feed_datetime_returns_none_for_junk() -> None:
    assert parse_feed_datetime(None) is None
    assert parse_feed_datetime("") is None
    assert parse_feed_datetime("not a date") is None


def test_parse_time_of_day() -> None:
    assert parse_time_of_day("07:00") == time(7, 0)
    assert parse_time_of_day("23:59") == time(23, 59)
    with pytest.raises(ValueError):
        parse_time_of_day("7:00")
    with pytest.raises(ValueError):
        parse_time_of_day("24:00")


def test_winter_and_summer_offsets() -> None:
    winter = at_local_time(date(2026, 1, 15), time(7, 0), LISBON)
    summer = at_local_time(date(2026, 7, 15), time(7, 0), LISBON)
    assert winter == datetime(2026, 1, 15, 7, 0, tzinfo=UTC)
    assert summer == datetime(2026, 7, 15, 6, 0, tzinfo=UTC)


def test_spring_forward_nonexistent_local_time_is_resolved_forward() -> None:
    # 2026-03-29 01:00 Europe/Lisbon jumps to 02:00. 01:30 does not exist.
    resolved = at_local_time(date(2026, 3, 29), time(1, 30), LISBON)
    assert resolved == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    assert resolved.astimezone(LISBON).hour == 2


def test_autumn_fold_uses_the_earlier_instant() -> None:
    # 2026-10-25 02:00 Europe/Lisbon falls back to 01:00; 01:30 happens twice.
    resolved = at_local_time(date(2026, 10, 25), time(1, 30), LISBON)
    assert resolved == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)


def test_local_date_and_start_of_day() -> None:
    late_utc = datetime(2026, 11, 25, 23, 30, tzinfo=UTC)
    assert local_date_of(late_utc, LISBON) == date(2026, 11, 25)
    assert start_of_local_day(late_utc, LISBON) == datetime(2026, 11, 25, 0, 0, tzinfo=UTC)
    early_utc = datetime(2026, 11, 25, 0, 30, tzinfo=UTC)
    assert local_date_of(early_utc, LISBON) == date(2026, 11, 25)


def test_humanize_age() -> None:
    assert humanize_age(timedelta(seconds=30)) == "1 min"
    assert humanize_age(timedelta(hours=5)) == "5 h"
    assert humanize_age(timedelta(days=3)) == "3 d"
    assert humanize_age(timedelta(seconds=-60)) == "1 min"
