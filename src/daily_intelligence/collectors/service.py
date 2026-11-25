"""Collection orchestration.

Workers only fetch and parse; the main thread normalises, persists and updates
source health. That split keeps SQLite access on one thread and makes a single
bad feed unable to affect the rest of the cycle.

The whole cycle is bounded by a monotonic deadline. Threads cannot be killed, so
the deadline is enforced cooperatively: no new request starts after it, retries
stop, and every request has its own transport timeout.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from daily_intelligence.collectors.feed import ParsedFeed, parse_feed
from daily_intelligence.collectors.http import FetchResult
from daily_intelligence.configuration import Configuration, SourceConfig
from daily_intelligence.database.repository import Repository, SourceHealth
from daily_intelligence.errors import DailyIntelligenceError, FetchError, ParseError
from daily_intelligence.processing.articles import normalize_entries
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import format_utc

logger = logging.getLogger(__name__)

SourceStatus = Literal["succeeded", "unchanged", "failed"]


class FeedFetcher(Protocol):
    """The subset of :class:`~daily_intelligence.collectors.http.HttpFetcher` used here."""

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        deadline_monotonic: float | None = None,
    ) -> FetchResult: ...


@dataclass(frozen=True)
class SourceTaskResult:
    """Raw worker output. Never contains database state."""

    source: SourceConfig
    fetch_result: FetchResult | None
    feed: ParsedFeed | None
    error: FetchError | ParseError | None
    elapsed_seconds: float


@dataclass(frozen=True)
class SourceOutcome:
    source_id: str
    source_name: str
    status: SourceStatus
    http_status: int | None
    entries_seen: int
    articles_new: int
    articles_updated: int
    articles_unchanged: int
    elapsed_seconds: float
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_name": self.source_name,
            "status": self.status,
            "http_status": self.http_status,
            "entries_seen": self.entries_seen,
            "articles_new": self.articles_new,
            "articles_updated": self.articles_updated,
            "articles_unchanged": self.articles_unchanged,
            "elapsed_seconds": self.elapsed_seconds,
            "error": self.error,
        }


@dataclass(frozen=True)
class CollectionReport:
    run_id: str
    slot: str
    trigger: str
    started_at: datetime
    finished_at: datetime
    outcome: str
    sources_attempted: int
    sources_succeeded: int
    sources_failed: int
    sources_unchanged: int
    entries_seen: int
    articles_new: int
    articles_updated: int
    outcomes: tuple[SourceOutcome, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "slot": self.slot,
            "trigger": self.trigger,
            "started_at": format_utc(self.started_at),
            "finished_at": format_utc(self.finished_at),
            "outcome": self.outcome,
            "sources_attempted": self.sources_attempted,
            "sources_succeeded": self.sources_succeeded,
            "sources_failed": self.sources_failed,
            "sources_unchanged": self.sources_unchanged,
            "entries_seen": self.entries_seen,
            "articles_new": self.articles_new,
            "articles_updated": self.articles_updated,
            "outcomes": [outcome.to_dict() for outcome in self.outcomes],
        }


class _HostLimiter:
    """At most ``limit`` concurrent requests per hostname."""

    def __init__(self, limit: int) -> None:
        self._limit = max(limit, 1)
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.Semaphore] = {}

    @contextmanager
    def slot(self, host: str) -> Iterator[None]:
        with self._lock:
            semaphore = self._semaphores.get(host)
            if semaphore is None:
                semaphore = threading.Semaphore(self._limit)
                self._semaphores[host] = semaphore
        semaphore.acquire()
        try:
            yield
        finally:
            semaphore.release()


class CollectionService:
    """Run one collection cycle over every enabled source."""

    def __init__(
        self,
        config: Configuration,
        repository: Repository,
        fetcher: FeedFetcher,
        *,
        clock: Clock | None = None,
        id_factory: Callable[[], str] | None = None,
        max_workers: int | None = None,
    ) -> None:
        self._config = config
        self._repository = repository
        self._fetcher = fetcher
        self._clock: Clock = clock or repository.clock or SystemClock()
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self._max_workers = max_workers or config.settings.collection.max_workers
        self._settings = config.settings.collection
        self._limiter = _HostLimiter(self._settings.max_per_host)

    # -- public API ---------------------------------------------------------

    def collect(self, *, trigger: str = "manual", slot: str | None = None) -> CollectionReport:
        """Fetch, parse, persist and record one cycle.

        A per-source failure is recorded and does not abort the cycle. A database
        failure is not isolated: it aborts the cycle because continuing would
        corrupt the run accounting.
        """
        started_at = self._clock.now()
        run_id = self._id_factory()
        slot_text = slot or format_utc(started_at)
        self._repository.sync_sources(self._config.sources)
        self._repository.start_collection_run(run_id, slot_text, trigger)

        sources = self._config.enabled_sources()
        deadline = time.monotonic() + self._settings.cycle_deadline_seconds
        health = self._repository.health()
        logger.info(
            "collection started",
            extra={"run_id": run_id, "trigger": trigger, "sources": len(sources)},
        )

        outcomes: list[SourceOutcome] = []
        try:
            results = self._fetch_all(sources, health, deadline)
            for result in sorted(results, key=lambda item: item.source.id):
                outcomes.append(self._process(result, now=started_at))
        except BaseException as exc:
            succeeded_so_far = sum(1 for outcome in outcomes if outcome.status == "succeeded")
            unchanged_so_far = sum(1 for outcome in outcomes if outcome.status == "unchanged")
            self._repository.finish_collection_run(
                run_id,
                outcome="failed",
                sources_attempted=len(sources),
                sources_succeeded=succeeded_so_far,
                sources_failed=len(sources) - succeeded_so_far - unchanged_so_far,
                sources_unchanged=unchanged_so_far,
                entries_seen=sum(outcome.entries_seen for outcome in outcomes),
                articles_new=sum(outcome.articles_new for outcome in outcomes),
                articles_updated=sum(outcome.articles_updated for outcome in outcomes),
                error_summary=f"collection aborted: {exc}"[:2000],
            )
            raise

        finished_at = self._clock.now()
        succeeded = sum(1 for outcome in outcomes if outcome.status == "succeeded")
        unchanged = sum(1 for outcome in outcomes if outcome.status == "unchanged")
        failed = sum(1 for outcome in outcomes if outcome.status == "failed")
        if not sources:
            outcome = "empty"
        elif failed == len(sources):
            outcome = "failed"
        elif failed:
            outcome = "partial"
        else:
            outcome = "ok"

        errors = [f"{item.source_id}: {item.error}" for item in outcomes if item.error]
        self._repository.finish_collection_run(
            run_id,
            outcome=outcome,
            sources_attempted=len(sources),
            sources_succeeded=succeeded,
            sources_failed=failed,
            sources_unchanged=unchanged,
            entries_seen=sum(item.entries_seen for item in outcomes),
            articles_new=sum(item.articles_new for item in outcomes),
            articles_updated=sum(item.articles_updated for item in outcomes),
            error_summary="; ".join(errors)[:2000] if errors else None,
        )

        report = CollectionReport(
            run_id=run_id,
            slot=slot_text,
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            outcome=outcome,
            sources_attempted=len(sources),
            sources_succeeded=succeeded,
            sources_failed=failed,
            sources_unchanged=unchanged,
            entries_seen=sum(item.entries_seen for item in outcomes),
            articles_new=sum(item.articles_new for item in outcomes),
            articles_updated=sum(item.articles_updated for item in outcomes),
            outcomes=tuple(outcomes),
        )
        logger.info(
            "collection finished",
            extra={
                "run_id": run_id,
                "outcome": outcome,
                "succeeded": succeeded,
                "unchanged": unchanged,
                "failed": failed,
                "articles_new": report.articles_new,
                "articles_updated": report.articles_updated,
            },
        )
        return report

    # -- fetching -----------------------------------------------------------

    def _fetch_all(
        self,
        sources: tuple[SourceConfig, ...],
        health: dict[str, SourceHealth],
        deadline: float,
    ) -> list[SourceTaskResult]:
        if not sources:
            return []
        workers = max(1, min(self._max_workers, len(sources)))
        results: list[SourceTaskResult] = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="collect") as pool:
            futures: dict[Future[SourceTaskResult], SourceConfig] = {
                pool.submit(self._fetch_source, source, health.get(source.id), deadline): source
                for source in sources
            }
            for future in as_completed(futures):
                source = futures[future]
                try:
                    results.append(future.result())
                except BaseException as exc:  # pragma: no cover - defensive
                    results.append(
                        SourceTaskResult(
                            source=source,
                            fetch_result=None,
                            feed=None,
                            error=FetchError(f"collector crashed: {exc}"),
                            elapsed_seconds=0.0,
                        )
                    )
        return results

    def _fetch_source(
        self,
        source: SourceConfig,
        health: SourceHealth | None,
        deadline: float,
    ) -> SourceTaskResult:
        started = time.monotonic()
        host = urlsplit(source.url).hostname or source.url
        try:
            if time.monotonic() >= deadline:
                raise FetchError("collection deadline reached before fetching")
            with self._limiter.slot(host):
                if time.monotonic() >= deadline:
                    raise FetchError("collection deadline reached before fetching")
                result = self._fetcher.fetch(
                    source.url,
                    etag=health.etag if health else None,
                    last_modified=health.last_modified if health else None,
                    deadline_monotonic=deadline,
                )
            feed: ParsedFeed | None = None
            if not result.not_modified:
                feed = parse_feed(
                    result.content or b"",
                    max_entries=self._settings.max_entries_per_feed,
                )
            return SourceTaskResult(
                source=source,
                fetch_result=result,
                feed=feed,
                error=None,
                elapsed_seconds=round(time.monotonic() - started, 3),
            )
        except (FetchError, ParseError) as exc:
            return SourceTaskResult(
                source=source,
                fetch_result=None,
                feed=None,
                error=exc,
                elapsed_seconds=round(time.monotonic() - started, 3),
            )
        except Exception as exc:  # one source must not abort the cycle
            return SourceTaskResult(
                source=source,
                fetch_result=None,
                feed=None,
                error=FetchError(f"unexpected collector error: {exc}"),
                elapsed_seconds=round(time.monotonic() - started, 3),
            )

    # -- persistence --------------------------------------------------------

    def _process(self, result: SourceTaskResult, *, now: datetime) -> SourceOutcome:
        source = result.source
        if result.error is not None:
            self._record_failure(source, result.error, now=now)
            logger.warning(
                "source collection failed",
                extra={"source_id": source.id, "error": str(result.error)},
            )
            return SourceOutcome(
                source_id=source.id,
                source_name=source.name,
                status="failed",
                http_status=getattr(result.error, "status_code", None),
                entries_seen=0,
                articles_new=0,
                articles_updated=0,
                articles_unchanged=0,
                elapsed_seconds=result.elapsed_seconds,
                error=str(result.error),
            )

        fetched = result.fetch_result
        if fetched is None:  # pragma: no cover - defensive
            error = FetchError("collector returned neither a response nor an error")
            self._record_failure(source, error, now=now)
            return SourceOutcome(
                source_id=source.id,
                source_name=source.name,
                status="failed",
                http_status=None,
                entries_seen=0,
                articles_new=0,
                articles_updated=0,
                articles_unchanged=0,
                elapsed_seconds=result.elapsed_seconds,
                error=str(error),
            )

        if fetched.not_modified:
            self._repository.mark_source_unchanged(
                source.id, status_code=fetched.status_code, now=now
            )
            return SourceOutcome(
                source_id=source.id,
                source_name=source.name,
                status="unchanged",
                http_status=fetched.status_code,
                entries_seen=0,
                articles_new=0,
                articles_updated=0,
                articles_unchanged=0,
                elapsed_seconds=result.elapsed_seconds,
            )

        entries = result.feed.entries if result.feed is not None else ()
        try:
            articles = normalize_entries(
                entries,
                source,
                now=now,
                future_tolerance_hours=self._settings.future_tolerance_hours,
            )
            persisted = self._repository.persist_articles(source.id, articles, now=now)
            self._repository.mark_source_success(
                source.id,
                status_code=fetched.status_code,
                etag=fetched.etag,
                last_modified=fetched.last_modified,
                entry_count=len(entries),
                now=now,
            )
        except (DailyIntelligenceError, sqlite3.Error) as exc:
            self._record_failure(source, FetchError(f"persistence failed: {exc}"), now=now)
            logger.error(
                "source persistence failed",
                extra={"source_id": source.id, "error": str(exc)},
            )
            return SourceOutcome(
                source_id=source.id,
                source_name=source.name,
                status="failed",
                http_status=fetched.status_code,
                entries_seen=len(entries),
                articles_new=0,
                articles_updated=0,
                articles_unchanged=0,
                elapsed_seconds=result.elapsed_seconds,
                error=f"persistence failed: {exc}",
            )

        return SourceOutcome(
            source_id=source.id,
            source_name=source.name,
            status="succeeded",
            http_status=fetched.status_code,
            entries_seen=len(entries),
            articles_new=persisted.new_articles,
            articles_updated=persisted.updated_articles,
            articles_unchanged=persisted.unchanged_articles,
            elapsed_seconds=result.elapsed_seconds,
        )

    def _record_failure(
        self, source: SourceConfig, error: FetchError | ParseError, *, now: datetime
    ) -> None:
        self._repository.mark_source_failure(
            source.id,
            error=str(error),
            status_code=getattr(error, "status_code", None),
            now=now,
        )


__all__ = [
    "CollectionReport",
    "CollectionService",
    "FeedFetcher",
    "SourceOutcome",
    "SourceTaskResult",
]
