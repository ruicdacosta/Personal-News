"""Wall-clock schedule calculations, including DST transitions."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from daily_intelligence.configuration import SchedulerSection
from daily_intelligence.services.schedule import (
    daily_schedule,
    deadline_for,
    local_collection_times,
    next_collection_after,
    publication_for,
)

LISBON = ZoneInfo("Europe/Lisbon")


def _section(**overrides: object) -> SchedulerSection:
    values: dict[str, object] = {}
    values.update(overrides)
    return SchedulerSection.model_validate(values)


def test_180_minute_slots_include_the_pre_collection() -> None:
    times = local_collection_times(180, time(6, 45))
    assert times == (
        time(0, 0),
        time(3, 0),
        time(6, 0),
        time(6, 45),
        time(9, 0),
        time(12, 0),
        time(15, 0),
        time(18, 0),
        time(21, 0),
    )


def test_240_minute_slots_align_to_midnight() -> None:
    assert local_collection_times(240) == (
        time(0, 0),
        time(4, 0),
        time(8, 0),
        time(12, 0),
        time(16, 0),
        time(20, 0),
    )


def test_sub_hour_interval_uses_minute_slots() -> None:
    times = local_collection_times(45)
    assert times[0] == time(0, 0)
    assert times[1] == time(0, 45)
    assert times[-1] == time(23, 15)
    assert len(times) == 32


def test_invalid_interval_is_rejected() -> None:
    with pytest.raises(ValueError):
        local_collection_times(0)


def test_normal_day_resolves_lisbon_winter_offsets() -> None:
    schedule = daily_schedule(date(2026, 11, 25), _section(), LISBON)
    assert schedule.publication == datetime(2026, 11, 25, 7, 0, tzinfo=UTC)
    assert schedule.recovery_deadline == datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    assert schedule.preparation == datetime(2026, 11, 25, 6, 55, tzinfo=UTC)
    assert schedule.pre_collection == datetime(2026, 11, 25, 6, 45, tzinfo=UTC)
    assert len(schedule.collection_slots) == 9
    assert schedule.collection_slots == tuple(sorted(set(schedule.collection_slots)))


def test_spring_forward_keeps_local_wall_clock_slots() -> None:
    # Lisbon moves from UTC+0 to UTC+1 at 01:00 UTC on 2026-03-29.
    schedule = daily_schedule(date(2026, 3, 29), _section(), LISBON)
    assert schedule.publication == datetime(2026, 3, 29, 6, 0, tzinfo=UTC)
    assert schedule.recovery_deadline == datetime(2026, 3, 29, 11, 0, tzinfo=UTC)
    assert schedule.collection_slots[0] == datetime(2026, 3, 29, 0, 0, tzinfo=UTC)
    assert datetime(2026, 3, 29, 2, 0, tzinfo=UTC) in schedule.collection_slots
    assert len(schedule.collection_slots) == len(set(schedule.collection_slots))


def test_autumn_fold_deduplicates_instants() -> None:
    # Lisbon repeats 01:00-02:00 local on 2026-10-25. fold=0 picks the first.
    schedule = daily_schedule(date(2026, 10, 25), _section(collection_interval_minutes=60), LISBON)
    assert schedule.publication == datetime(2026, 10, 25, 7, 0, tzinfo=UTC)
    assert len(schedule.collection_slots) == len(set(schedule.collection_slots))
    assert schedule.collection_slots == tuple(sorted(schedule.collection_slots))
    # Local 01:00 is ambiguous; fold=0 resolves it to the first occurrence
    # (WEST, UTC+1), so 00:00 UTC is scheduled and the repeated 01:00 UTC is not.
    assert datetime(2026, 10, 25, 0, 0, tzinfo=UTC) in schedule.collection_slots
    assert datetime(2026, 10, 25, 1, 0, tzinfo=UTC) not in schedule.collection_slots


def test_next_collection_after_is_strictly_in_the_future() -> None:
    section = _section()
    now = datetime(2026, 11, 25, 6, 0, tzinfo=UTC)
    assert next_collection_after(now, section, LISBON) == datetime(2026, 11, 25, 6, 45, tzinfo=UTC)
    exactly = datetime(2026, 11, 25, 6, 45, tzinfo=UTC)
    assert next_collection_after(exactly, section, LISBON) == datetime(
        2026, 11, 25, 9, 0, tzinfo=UTC
    )


def test_next_collection_after_crosses_midnight() -> None:
    section = _section()
    now = datetime(2026, 11, 25, 21, 30, tzinfo=UTC)
    assert next_collection_after(now, section, LISBON) == datetime(2026, 11, 26, 0, 0, tzinfo=UTC)


def test_next_collection_after_spring_forward() -> None:
    section = _section()
    now = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    assert next_collection_after(now, section, LISBON) == datetime(2026, 3, 29, 2, 0, tzinfo=UTC)


def test_deadline_and_publication_helpers() -> None:
    section = _section()
    day = date(2026, 3, 29)
    assert publication_for(day, section, LISBON) == datetime(2026, 3, 29, 6, 0, tzinfo=UTC)
    assert deadline_for(day, section, LISBON) == datetime(2026, 3, 29, 11, 0, tzinfo=UTC)
