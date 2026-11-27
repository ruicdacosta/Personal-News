"""Local wall-clock schedule calculations.

All values are resolved through ``zoneinfo`` rather than host timezone or fixed
UTC offsets, so a container running in UTC still fires at the intended Lisbon
wall-clock time. On the spring transition a nonexistent local time is shifted
forward by the tz database; on the autumn transition ``fold=0`` selects the first
occurrence. Slots are deduplicated by instant, so a DST change cannot schedule
the same job twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from daily_intelligence.configuration import SchedulerSection
from daily_intelligence.utils.timeutil import at_local_time, parse_time_of_day


@dataclass(frozen=True)
class DailySchedule:
    collection_slots: tuple[datetime, ...]
    pre_collection: datetime
    preparation: datetime
    publication: datetime
    recovery_deadline: datetime


def local_collection_times(
    interval_minutes: int, pre_collection: time | None = None
) -> tuple[time, ...]:
    """Local times for regular collection, optionally including the extra slot."""
    if interval_minutes <= 0:
        raise ValueError("collection interval must be positive")
    times: list[time] = []
    if interval_minutes >= 60 and interval_minutes % 60 == 0:
        step = interval_minutes // 60
        times = [time(hour, 0) for hour in range(0, 24, step)]
    elif 60 % interval_minutes == 0:
        step = interval_minutes
        times = [time(hour, minute) for hour in range(24) for minute in range(0, 60, step)]
    else:
        minute_of_day = 0
        while minute_of_day < 24 * 60:
            hour, minute = divmod(minute_of_day, 60)
            times.append(time(hour, minute))
            minute_of_day += interval_minutes
    if pre_collection is not None:
        times.append(pre_collection)
    return tuple(sorted(set(times)))


def daily_schedule(day: date, scheduler: SchedulerSection, tz: ZoneInfo) -> DailySchedule:
    """Resolve every collection, preparation and publication instant for ``day``."""
    pre = parse_time_of_day(scheduler.pre_collection_time)
    times = local_collection_times(scheduler.collection_interval_minutes, pre)
    slots = tuple(at_local_time(day, moment, tz) for moment in times)
    # ``at_local_time`` can collapse two local times onto one instant at a DST
    # boundary; keep one job rather than firing twice.
    unique_slots = tuple(sorted(set(slots)))
    return DailySchedule(
        collection_slots=unique_slots,
        pre_collection=at_local_time(day, pre, tz),
        preparation=at_local_time(day, parse_time_of_day(scheduler.preparation_time), tz),
        publication=at_local_time(day, parse_time_of_day(scheduler.publication_time), tz),
        recovery_deadline=at_local_time(day, parse_time_of_day(scheduler.recovery_deadline), tz),
    )


def next_collection_after(now: datetime, scheduler: SchedulerSection, tz: ZoneInfo) -> datetime:
    """The first regular or extra collection instant strictly after ``now``."""
    today = now.astimezone(tz).date()
    for offset in (0, 1):
        schedule = daily_schedule(today + timedelta(days=offset), scheduler, tz)
        for slot in schedule.collection_slots:
            if slot > now:
                return slot
    raise RuntimeError("could not compute a future collection slot")  # pragma: no cover


def deadline_for(day: date, scheduler: SchedulerSection, tz: ZoneInfo) -> datetime:
    return at_local_time(day, parse_time_of_day(scheduler.recovery_deadline), tz)


def publication_for(day: date, scheduler: SchedulerSection, tz: ZoneInfo) -> datetime:
    return at_local_time(day, parse_time_of_day(scheduler.publication_time), tz)


__all__ = [
    "DailySchedule",
    "daily_schedule",
    "deadline_for",
    "local_collection_times",
    "next_collection_after",
    "publication_for",
]
