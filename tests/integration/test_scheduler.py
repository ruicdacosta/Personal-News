"""Scheduler startup, catch-up, deadline and DST-aware wiring."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from apscheduler.triggers.cron import CronTrigger

from daily_intelligence.collectors.http import FetchResult
from daily_intelligence.configuration import (
    Configuration,
    SchedulerSection,
    Secrets,
)
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import LockError
from daily_intelligence.services.publishing import PublishingService, PublishReport
from daily_intelligence.services.scheduler import SchedulerService
from daily_intelligence.utils.clock import FrozenClock
from daily_intelligence.utils.locks import operation_lock
from daily_intelligence.utils.timeutil import format_utc
from tests.conftest import FAKE_PRODUCTION_WEBHOOK
from tests.integration.edition_support import (
    NOW,
    armed_configuration,
    make_configuration,
    make_database,
    seed,
)

SECRETS = Secrets(webhook_url=FAKE_PRODUCTION_WEBHOOK)


@dataclass
class StubFetcher:
    responses: dict[str, FetchResult]
    calls: list[str] = field(default_factory=list)

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        deadline_monotonic: float | None = None,
    ) -> FetchResult:
        self.calls.append(url)
        return self.responses[url]


@contextmanager
def _context(fetcher: StubFetcher) -> Iterator[StubFetcher]:
    yield fetcher


def _not_modified(url: str) -> FetchResult:
    return FetchResult(
        url=url,
        status_code=304,
        content=None,
        etag=None,
        last_modified=None,
        not_modified=True,
        attempts=1,
        elapsed_seconds=0.0,
    )


def _fetcher(config: Configuration) -> StubFetcher:
    return StubFetcher(
        {source.url: _not_modified(source.url) for source in config.enabled_sources()}
    )


def _publisher_factory(
    config: Configuration,
    clock: FrozenClock,
    requests: list[httpx.Request],
) -> object:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": f"discord-{len(requests)}"})

    def factory(repository: Repository) -> PublishingService:
        return PublishingService(
            config,
            repository,
            SECRETS,
            clock=clock,
            transport=httpx.MockTransport(handler),
            sleep=lambda seconds: None,
        )

    return factory


def _service(
    config: Configuration,
    database: Database,
    clock: FrozenClock,
    *,
    fetcher: StubFetcher | None = None,
    publisher_factory: object | None = None,
) -> SchedulerService:
    stub = fetcher or _fetcher(config)
    return SchedulerService(
        config,
        clock=clock,
        secrets=SECRETS,
        database_path=str(database.path),
        fetcher_factory=lambda: _context(stub),
        publisher_factory=publisher_factory,  # type: ignore[arg-type]
    )


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    return make_configuration(config_dir)


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    return make_database(tmp_path, frozen_clock)


def test_startup_runs_one_catch_up_and_records_heartbeat(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    service = _service(configuration, database, frozen_clock)

    first = service.startup(now=NOW)
    second = service.startup(now=NOW)

    assert first.catch_up_run is not None
    assert second.catch_up_run is None
    assert first.edition_action == "disabled"
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM collection_runs").fetchone()["n"] == 1
    )
    assert database.get_state("scheduler.heartbeat") == format_utc(NOW)
    assert database.get_state("scheduler.started_at") == format_utc(NOW)
    assert database.get_state("scheduler.next_collection_at") is not None


def test_stale_startup_catch_up_runs_again(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO collection_runs (id, slot, trigger, started_at, outcome)
            VALUES ('old', 'old', 'manual', ?, 'success')
            """,
            (format_utc(NOW - timedelta(hours=10)),),
        )
    service = _service(configuration, database, frozen_clock)

    report = service.startup(now=NOW)

    assert report.catch_up_run is not None
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM collection_runs").fetchone()["n"] == 2
    )


def test_startup_before_deadline_delivers_today(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    seed(config, database)
    frozen_clock.set(NOW + timedelta(hours=1))
    requests: list[httpx.Request] = []
    service = _service(
        config,
        database,
        frozen_clock,
        publisher_factory=_publisher_factory(config, frozen_clock, requests),
    )

    report = service.startup(now=frozen_clock.now())

    assert report.edition_action == "published"
    assert report.publish_report is not None
    assert report.publish_report.state == "published"
    assert requests
    edition = Repository(database).edition_by_date("2026-11-25")
    assert edition is not None
    assert edition["state"] == "published"


def test_startup_after_deadline_marks_the_edition_missed_without_sending(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    from daily_intelligence.services.editions import EditionService

    EditionService(config, repository, clock=frozen_clock).prepare()
    frozen_clock.set(NOW + timedelta(hours=6))
    requests: list[httpx.Request] = []
    service = _service(
        config,
        database,
        frozen_clock,
        publisher_factory=_publisher_factory(config, frozen_clock, requests),
    )

    report = service.startup(now=frozen_clock.now())

    assert report.edition_action == "missed"
    assert report.missed_editions == ("2026-11-25",)
    assert requests == []
    assert Repository(database).edition_by_date("2026-11-25")["state"] == "missed"


def test_confirmed_delivery_is_never_repeated(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    seed(config, database)
    frozen_clock.set(NOW + timedelta(hours=1))
    requests: list[httpx.Request] = []
    service = _service(
        config,
        database,
        frozen_clock,
        publisher_factory=_publisher_factory(config, frozen_clock, requests),
    )
    first = service.startup(now=frozen_clock.now())
    sent = len(requests)

    frozen_clock.set(NOW + timedelta(hours=2))
    second = service.startup(now=frozen_clock.now())

    assert first.edition_action == "published"
    assert second.edition_action == "already_published"
    assert len(requests) == sent


def test_unarmed_startup_never_prepares_or_publishes(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    seed(configuration, database)
    frozen_clock.set(NOW + timedelta(hours=1))
    requests: list[httpx.Request] = []
    service = _service(
        configuration,
        database,
        frozen_clock,
        publisher_factory=_publisher_factory(configuration, frozen_clock, requests),
    )

    report = service.startup(now=frozen_clock.now())

    assert report.edition_action == "disabled"
    assert requests == []
    assert database.connect().execute("SELECT COUNT(*) AS n FROM editions").fetchone()["n"] == 0


def test_prepare_is_armed_only(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    unarmed = _service(configuration, database, frozen_clock)
    assert unarmed.prepare(now=NOW) is None
    assert database.connect().execute("SELECT COUNT(*) AS n FROM editions").fetchone()["n"] == 0

    config = armed_configuration(configuration)
    armed = _service(config, database, frozen_clock)
    result = armed.prepare(now=NOW)

    assert result is not None
    assert result.created is True
    assert repository.edition_by_date("2026-11-25")["state"] == "prepared"


def test_mark_missed_only_touches_prepared_editions_after_the_deadline(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    from daily_intelligence.services.editions import EditionService

    EditionService(config, repository, clock=frozen_clock).prepare()
    service = _service(config, database, frozen_clock)

    assert service.mark_missed(now=NOW + timedelta(hours=1)) == ()
    assert repository.edition_by_date("2026-11-25")["state"] == "prepared"
    assert service.mark_missed(now=NOW + timedelta(hours=6)) == ("2026-11-25",)
    assert repository.edition_by_date("2026-11-25")["state"] == "missed"
    assert service.mark_missed(now=NOW + timedelta(hours=7)) == ()


def test_build_scheduler_registers_wall_clock_jobs(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    service = _service(configuration, database, frozen_clock)
    scheduler = service.build_scheduler()
    jobs = {job.id for job in scheduler.get_jobs()}

    assert scheduler.timezone.key == "Europe/Lisbon"
    assert jobs == {
        "collect-0000",
        "collect-0300",
        "collect-0600",
        "collect-0645",
        "collect-0900",
        "collect-1200",
        "collect-1500",
        "collect-1800",
        "collect-2100",
        "prepare",
        "publish",
        "deadline",
        "heartbeat",
        "maintenance",
        "discord-cleanup",
    }
    cleanup_job = next(job for job in scheduler.get_jobs() if job.id == "discord-cleanup")
    assert isinstance(cleanup_job.trigger, CronTrigger)
    assert "hour='7'" in repr(cleanup_job.trigger)
    assert "minute='5'" in repr(cleanup_job.trigger)


def test_build_scheduler_supports_elapsed_collection(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    scheduler_settings = SchedulerSection(
        collection_mode="elapsed", collection_interval_minutes=120
    )
    settings = configuration.settings.model_copy(update={"scheduler": scheduler_settings})
    config = replace(configuration, settings=settings)
    service = _service(config, database, frozen_clock)
    jobs = {job.id for job in service.build_scheduler().get_jobs()}

    assert "collect-elapsed" in jobs
    assert "collect-0645" in jobs
    assert "collect-0000" not in jobs


def test_collection_lock_prevents_overlapping_work(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    settings = configuration.settings.model_copy(
        update={
            "storage": configuration.settings.storage.model_copy(update={"lock_timeout_seconds": 0})
        }
    )
    config = replace(configuration, settings=settings)
    service = _service(config, database, frozen_clock)

    with (
        operation_lock(database.path, "collection", timeout_seconds=0),
        pytest.raises(LockError),
    ):
        service.collect(trigger="manual")


def test_publish_report_shape_is_stable() -> None:
    report = PublishReport(
        edition_id="2026-11-25-abcdef12",
        edition_date="2026-11-25",
        state="published",
        confirmed=2,
        retryable=0,
        failed=0,
        ambiguous=0,
        skipped=0,
        pending=0,
        attempts=2,
    )
    assert report.to_dict()["messages"]["confirmed"] == 2
