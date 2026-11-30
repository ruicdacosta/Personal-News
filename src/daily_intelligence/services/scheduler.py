"""Scheduler, startup reconciliation and per-operation locking.

APScheduler owns periodic work, but every operation is also callable directly.
That keeps the interesting behaviour (catch-up, deadline handling, restart
recovery) testable with a frozen clock and no sleeping.

Design notes:

* Schedule definitions are derived from configuration at every start, so they do
  not need an APScheduler job store. Operational state (heartbeat, last runs) is
  persisted in SQLite instead.
* Jobs open their own short-lived SQLite connection. APScheduler runs jobs on
  worker threads, and SQLite connections must not cross threads.
* Each workflow takes its own advisory lock (``collection``, ``preparation``,
  ``publication``, ``maintenance``). No lock is held for the lifetime of the
  scheduler, so manual commands can run between jobs.
* Scheduled preparation and publication are skipped unless publication is armed
  *and* a production webhook exists. An unarmed installation never freezes an
  edition or writes delivery history.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Protocol

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from daily_intelligence.collectors.http import FetchPolicy, HttpFetcher
from daily_intelligence.collectors.service import CollectionReport, CollectionService, FeedFetcher
from daily_intelligence.configuration import Configuration, Secrets, resolve_secrets
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import ConfigurationError, LockError, OperatorError
from daily_intelligence.services.editions import (
    EditionResult,
    EditionService,
    parse_edition_date,
)
from daily_intelligence.services.maintenance import MaintenanceService
from daily_intelligence.services.publishing import (
    MessageCleanupReport,
    PublishingService,
    PublishReport,
)
from daily_intelligence.services.schedule import (
    deadline_for,
    local_collection_times,
    next_collection_after,
    publication_for,
)
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.locks import operation_lock
from daily_intelligence.utils.timeutil import (
    format_utc,
    local_date_of,
    parse_time_of_day,
)

logger = logging.getLogger(__name__)

FetcherFactory = Callable[[], AbstractContextManager[FeedFetcher]]
PublisherFactory = Callable[[Repository], "Publisher"]


class Publisher(Protocol):
    def publish_edition(
        self,
        edition_date: str,
        *,
        confirm: bool,
        now: datetime | None = None,
        deadline: datetime | None = None,
    ) -> PublishReport: ...

    def recover_startup(self, *, now: datetime | None = None) -> int: ...


@dataclass(frozen=True)
class StartupReport:
    recovered_messages: int
    catch_up_run: CollectionReport | None
    missed_editions: tuple[str, ...]
    edition_action: str
    edition_date: str | None
    publish_report: PublishReport | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "recovered_messages": self.recovered_messages,
            "catch_up_run": self.catch_up_run.to_dict() if self.catch_up_run else None,
            "missed_editions": list(self.missed_editions),
            "edition_action": self.edition_action,
            "edition_date": self.edition_date,
            "publish_report": self.publish_report.to_dict() if self.publish_report else None,
        }


class SchedulerService:
    def __init__(
        self,
        config: Configuration,
        *,
        clock: Clock | None = None,
        secrets: Secrets | None = None,
        database_path: str | None = None,
        fetcher_factory: FetcherFactory | None = None,
        publisher_factory: PublisherFactory | None = None,
    ) -> None:
        self._config = config
        self._clock: Clock = clock or SystemClock()
        self._secrets = secrets if secrets is not None else resolve_secrets(config)
        self._database_path = database_path or config.settings.storage.database_path
        self._fetcher_factory = fetcher_factory or self._default_fetcher
        self._publisher_factory = publisher_factory or self._default_publisher
        self._stop = threading.Event()
        self._scheduler: BackgroundScheduler | None = None
        self._signals_installed = False

    # -- lifecycle ----------------------------------------------------------

    def run(self) -> int:
        """Start the scheduler and block until SIGTERM/SIGINT."""
        self._install_signal_handlers()
        report = self.startup()
        logger.info("scheduler started", extra=report.to_dict())
        scheduler = self.build_scheduler()
        self._scheduler = scheduler
        scheduler.start()
        try:
            while not self._stop.wait(1.0):
                pass
        finally:
            logger.info("scheduler stopping")
            scheduler.shutdown(wait=True)
            self._record_stopped()
        return 0

    def stop(self) -> None:
        self._stop.set()

    def _install_signal_handlers(self) -> None:
        if self._signals_installed:
            return
        try:
            signal.signal(signal.SIGTERM, self._handle_signal)
            signal.signal(signal.SIGINT, self._handle_signal)
        except ValueError:  # pragma: no cover - only when not the main thread
            return
        self._signals_installed = True

    def _handle_signal(self, signum: int, _frame: object) -> None:
        logger.info("shutdown signal received", extra={"signal": signum})
        self._stop.set()

    def _record_stopped(self) -> None:
        try:
            with self._session() as (database, _repository):
                database.set_state("scheduler.stopped_at", format_utc(self._clock.now()))
        except Exception:  # pragma: no cover - shutdown must not raise
            logger.exception("could not record scheduler shutdown")

    # -- startup ------------------------------------------------------------

    def startup(self, *, now: datetime | None = None) -> StartupReport:
        started_at = now or self._clock.now()
        with self._migrated_session() as (database, repository):
            repository.sync_sources(self._config.sources)
            publisher = self._publisher_factory(repository)
            recovered = publisher.recover_startup(now=started_at)
            database.set_state("scheduler.started_at", format_utc(started_at))
            database.set_state("scheduler.heartbeat", format_utc(started_at))
            database.set_state(
                "scheduler.next_collection_at",
                format_utc(
                    next_collection_after(
                        started_at, self._config.settings.scheduler, self._config.timezone
                    )
                ),
            )
        if self._config.settings.publication.enabled and not self._secrets.has_production:
            logger.warning(
                "publication is enabled but no production webhook is configured; "
                "scheduled publication stays disabled"
            )

        missed = self.mark_missed(now=started_at)
        catch_up = self._catch_up_if_stale(started_at)
        action, edition_date, publish_report = self._startup_delivery(started_at, missed=missed)
        report = StartupReport(
            recovered_messages=recovered,
            catch_up_run=catch_up,
            missed_editions=missed,
            edition_action=action,
            edition_date=edition_date,
            publish_report=publish_report,
        )
        logger.info("startup reconciliation finished", extra=report.to_dict())
        return report

    def _catch_up_if_stale(self, now: datetime) -> CollectionReport | None:
        max_age = timedelta(minutes=self._config.settings.scheduler.startup_catchup_max_age_minutes)
        with self._session() as (_database, repository):
            latest = repository.latest_collection_started_at()
        stale = latest is None or (now - latest) > max_age
        if not stale:
            return None
        logger.info(
            "startup catch-up collection",
            extra={"latest_collection_at": format_utc(latest) if latest else None},
        )
        return self.collect(trigger="startup", now=now)

    def _startup_delivery(
        self, now: datetime, *, missed: tuple[str, ...]
    ) -> tuple[str, str | None, PublishReport | None]:
        if not self._armed:
            return "disabled", None, None
        today = local_date_of(now, self._config.timezone)
        date_text = today.isoformat()
        if now >= deadline_for(today, self._config.settings.scheduler, self._config.timezone):
            return ("missed" if date_text in missed else "none"), date_text, None
        if now < publication_for(today, self._config.settings.scheduler, self._config.timezone):
            return "deferred", date_text, None
        with self._session() as (_database, repository):
            existing = repository.edition_for(
                self._config.settings.publication.destination_alias, date_text
            )
        if existing is not None and str(existing["state"]) == "published":
            return "already_published", date_text, None
        report = self.publish(now=now)
        return ("published" if report is not None else "none"), date_text, report

    # -- operations ---------------------------------------------------------

    def collect(
        self,
        *,
        trigger: str = "scheduled",
        slot: str | None = None,
        now: datetime | None = None,
    ) -> CollectionReport:
        with self._lock("collection"), self._session() as (database, repository):
            with self._fetcher_factory() as fetcher:
                report = CollectionService(
                    self._config, repository, fetcher, clock=self._clock
                ).collect(trigger=trigger, slot=slot)
            database.set_state("scheduler.last_collection_at", format_utc(report.finished_at))
            database.set_state("scheduler.last_collection_outcome", report.outcome)
            database.set_state(
                "scheduler.next_collection_at",
                format_utc(
                    next_collection_after(
                        now or self._clock.now(),
                        self._config.settings.scheduler,
                        self._config.timezone,
                    )
                ),
            )
            return report

    def prepare(self, *, now: datetime | None = None) -> EditionResult | None:
        if not self._armed:
            return None
        prepared_at = now or self._clock.now()
        today = local_date_of(prepared_at, self._config.timezone)
        if prepared_at >= deadline_for(
            today, self._config.settings.scheduler, self._config.timezone
        ):
            self.mark_missed(now=prepared_at)
            return None
        with self._lock("preparation"), self._session() as (database, repository):
            result = EditionService(self._config, repository, clock=self._clock).prepare(
                now=prepared_at, edition_date=today.isoformat()
            )
            database.set_state("scheduler.last_preparation_at", format_utc(prepared_at))
            database.set_state("scheduler.last_prepared_edition", str(result.edition["id"]))
            return result

    def publish(self, *, now: datetime | None = None) -> PublishReport | None:
        if not self._armed:
            return None
        published_at = now or self._clock.now()
        today = local_date_of(published_at, self._config.timezone)
        deadline = deadline_for(today, self._config.settings.scheduler, self._config.timezone)
        if published_at >= deadline:
            self.mark_missed(now=published_at)
            return None
        with self._lock("publication"), self._session() as (database, repository):
            publisher = self._publisher_factory(repository)
            try:
                report = publisher.publish_edition(
                    today.isoformat(),
                    confirm=True,
                    now=published_at,
                    deadline=deadline,
                )
            except OperatorError as exc:
                logger.info(
                    "scheduled publication skipped",
                    extra={"edition_date": today.isoformat(), "reason": str(exc)},
                )
                return None
            except ConfigurationError as exc:
                logger.warning(
                    "scheduled publication refused",
                    extra={"edition_date": today.isoformat(), "reason": str(exc)},
                )
                return None
            database.set_state("scheduler.last_publication_at", format_utc(published_at))
            database.set_state("scheduler.last_publication_state", report.state)
            return report

    def mark_missed(self, *, now: datetime | None = None) -> tuple[str, ...]:
        """Mark prepared editions whose recovery deadline has passed as missed."""
        checked_at = now or self._clock.now()
        missed: list[str] = []
        with self._lock("publication"), self._session() as (database, repository):
            for edition in repository.editions_in_states(["prepared"]):
                date_text = str(edition["edition_date"])
                try:
                    day = parse_edition_date(date_text)
                except ValueError:
                    logger.warning(
                        "edition has an invalid date and cannot be deadline-checked",
                        extra={"edition_id": str(edition["id"]), "date": date_text},
                    )
                    continue
                if checked_at < deadline_for(
                    day, self._config.settings.scheduler, self._config.timezone
                ):
                    continue
                repository.set_edition_state(str(edition["id"]), state="missed", now=checked_at)
                missed.append(date_text)
                logger.warning(
                    "edition marked missed after the recovery deadline",
                    extra={
                        "edition_id": str(edition["id"]),
                        "edition_date": date_text,
                    },
                )
            database.set_state("scheduler.last_deadline_at", format_utc(checked_at))
        return tuple(missed)

    def heartbeat(self, *, now: datetime | None = None) -> None:
        beat = now or self._clock.now()
        with self._session() as (database, _repository):
            database.set_state("scheduler.heartbeat", format_utc(beat))
            database.set_state(
                "scheduler.next_collection_at",
                format_utc(
                    next_collection_after(
                        beat, self._config.settings.scheduler, self._config.timezone
                    )
                ),
            )

    def maintenance(self, *, now: datetime | None = None) -> None:
        """Scheduled retention and backup pass."""
        checked_at = now or self._clock.now()
        with self._lock("maintenance"), self._session() as (database, repository):
            service = MaintenanceService(self._config, repository, clock=self._clock)
            service.cleanup()
            service.backup()
            database.set_state("scheduler.last_maintenance_at", format_utc(checked_at))

    def discord_cleanup(self, *, now: datetime | None = None) -> MessageCleanupReport:
        """Scheduled deletion of this webhook's own messages past retention."""
        checked_at = now or self._clock.now()
        with self._lock("maintenance"), self._session() as (database, repository):
            service = PublishingService(self._config, repository, self._secrets, clock=self._clock)
            report = service.cleanup_messages(now=checked_at, confirm=True)
            database.set_state("scheduler.last_discord_cleanup_at", format_utc(checked_at))
        logger.info("scheduled discord message cleanup finished", extra=report.to_dict())
        return report

    # -- scheduler wiring ---------------------------------------------------

    def build_scheduler(self) -> BackgroundScheduler:
        scheduler = BackgroundScheduler(timezone=self._config.timezone)
        scheduler_settings = self._config.settings.scheduler
        grace = scheduler_settings.misfire_grace_seconds

        def add(job: Callable[[], None], trigger: Any, job_id: str) -> None:
            scheduler.add_job(
                job,
                trigger,
                id=job_id,
                name=job_id,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=grace,
            )

        if scheduler_settings.collection_mode == "wall_clock":
            for moment in local_collection_times(
                scheduler_settings.collection_interval_minutes,
                parse_time_of_day(scheduler_settings.pre_collection_time),
            ):
                add(
                    partial(self._job_collect, moment.hour, moment.minute),
                    CronTrigger(
                        hour=moment.hour, minute=moment.minute, timezone=self._config.timezone
                    ),
                    f"collect-{moment.hour:02d}{moment.minute:02d}",
                )
        else:
            add(
                partial(self._job_collect, None, None),
                IntervalTrigger(
                    minutes=scheduler_settings.collection_interval_minutes,
                    timezone=self._config.timezone,
                ),
                "collect-elapsed",
            )
            pre = parse_time_of_day(scheduler_settings.pre_collection_time)
            add(
                partial(self._job_collect, pre.hour, pre.minute),
                CronTrigger(hour=pre.hour, minute=pre.minute, timezone=self._config.timezone),
                f"collect-{pre.hour:02d}{pre.minute:02d}",
            )

        preparation = parse_time_of_day(scheduler_settings.preparation_time)
        add(
            self._job_prepare,
            CronTrigger(
                hour=preparation.hour, minute=preparation.minute, timezone=self._config.timezone
            ),
            "prepare",
        )
        publication = parse_time_of_day(scheduler_settings.publication_time)
        add(
            self._job_publish,
            CronTrigger(
                hour=publication.hour, minute=publication.minute, timezone=self._config.timezone
            ),
            "publish",
        )
        deadline = parse_time_of_day(scheduler_settings.recovery_deadline)
        add(
            self._job_deadline,
            CronTrigger(hour=deadline.hour, minute=deadline.minute, timezone=self._config.timezone),
            "deadline",
        )
        add(self._job_heartbeat, IntervalTrigger(seconds=60), "heartbeat")
        add(
            self._job_maintenance,
            CronTrigger(hour=3, minute=30, timezone=self._config.timezone),
            "maintenance",
        )
        cleanup = parse_time_of_day(scheduler_settings.discord_cleanup_time)
        add(
            self._job_discord_cleanup,
            CronTrigger(hour=cleanup.hour, minute=cleanup.minute, timezone=self._config.timezone),
            "discord-cleanup",
        )
        return scheduler

    def _job_collect(self, hour: int | None, minute: int | None) -> None:
        slot = f"wall_clock:{hour:02d}:{minute:02d}" if hour is not None else None
        self._run_job(
            "collection",
            lambda: self.collect(trigger="scheduled", slot=slot),
        )

    def _job_prepare(self) -> None:
        self._run_job("preparation", self.prepare)

    def _job_publish(self) -> None:
        self._run_job("publication", self.publish)

    def _job_deadline(self) -> None:
        self._run_job("deadline", self.mark_missed)

    def _job_heartbeat(self) -> None:
        self._run_job("heartbeat", self.heartbeat)

    def _job_maintenance(self) -> None:
        self._run_job("maintenance", self.maintenance)

    def _job_discord_cleanup(self) -> None:
        self._run_job("discord-cleanup", self.discord_cleanup)

    def _run_job(self, name: str, func: Callable[[], object]) -> None:
        try:
            func()
        except LockError as exc:
            logger.warning(
                "scheduled job skipped because another operation holds the lock",
                extra={"job": name, "error": str(exc)},
            )
        except Exception:
            logger.exception("scheduled job failed", extra={"job": name})

    # -- helpers ------------------------------------------------------------

    @property
    def _armed(self) -> bool:
        return self._config.settings.publication.enabled and self._secrets.has_production

    def _default_fetcher(self) -> AbstractContextManager[FeedFetcher]:
        return HttpFetcher(self._fetch_policy(), clock=self._clock)

    def _fetch_policy(self) -> FetchPolicy:
        collection = self._config.settings.collection
        return FetchPolicy(
            allow_http=collection.allow_http,
            connect_timeout_seconds=collection.connect_timeout_seconds,
            request_timeout_seconds=collection.request_timeout_seconds,
            max_response_bytes=collection.max_response_bytes,
            max_redirects=collection.max_redirects,
            max_retries=collection.max_retries,
            retry_base_seconds=collection.retry_base_seconds,
            max_retry_after_seconds=collection.max_retry_after_seconds,
            user_agent=collection.user_agent,
        )

    def _default_publisher(self, repository: Repository) -> Publisher:
        return PublishingService(self._config, repository, self._secrets, clock=self._clock)

    def _lock(self, operation: str) -> AbstractContextManager[None]:
        return operation_lock(
            self._database_path,
            operation,
            timeout_seconds=self._config.settings.storage.lock_timeout_seconds,
        )

    @contextmanager
    def _session(self) -> Iterator[tuple[Database, Repository]]:
        database = Database(
            self._database_path,
            busy_timeout_ms=self._config.settings.storage.busy_timeout_ms,
            clock=self._clock,
        )
        try:
            database.assert_current()
            yield database, Repository(database, clock=self._clock)
        finally:
            database.close()

    @contextmanager
    def _migrated_session(self) -> Iterator[tuple[Database, Repository]]:
        database = Database(
            self._database_path,
            busy_timeout_ms=self._config.settings.storage.busy_timeout_ms,
            clock=self._clock,
        )
        try:
            database.migrate()
            database.assert_current()
            yield database, Repository(database, clock=self._clock)
        finally:
            database.close()


__all__ = [
    "FetcherFactory",
    "Publisher",
    "PublisherFactory",
    "SchedulerService",
    "StartupReport",
]
