"""Retention, backup and restore.

Retention is deliberately conservative: raw articles, derived rows and old
collection runs disappear, but edition snapshots and delivery history survive
unless the operator explicitly configures ``storage.edition_retention_days``.

Backups use SQLite's online backup API, never a file copy of a live WAL
database. A backup is verified with ``PRAGMA integrity_check`` and a schema
version check before it is reported as usable, and restore refuses to run without
``--confirm``.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from daily_intelligence.configuration import Configuration
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import OperatorError, StorageError
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import format_utc, local_date_of

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "news-"
BACKUP_SUFFIX = ".sqlite3"


@dataclass(frozen=True)
class CleanupReport:
    dry_run: bool
    article_cutoff: str
    articles: int
    story_history: int
    collection_runs: int
    empty_clusters: int
    edition_cutoff: str | None
    editions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "article_cutoff": self.article_cutoff,
            "articles": self.articles,
            "story_history": self.story_history,
            "collection_runs": self.collection_runs,
            "empty_clusters": self.empty_clusters,
            "edition_cutoff": self.edition_cutoff,
            "editions": self.editions,
        }


@dataclass(frozen=True)
class BackupReport:
    path: str
    size_bytes: int
    schema_version: int
    pruned: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "size_bytes": self.size_bytes,
            "schema_version": self.schema_version,
            "pruned": list(self.pruned),
        }


@dataclass(frozen=True)
class RestoreReport:
    path: str
    schema_before: int
    schema_after: int
    migrations_applied: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "schema_before": self.schema_before,
            "schema_after": self.schema_after,
            "migrations_applied": list(self.migrations_applied),
        }


class MaintenanceService:
    def __init__(
        self,
        config: Configuration,
        repository: Repository,
        *,
        clock: Clock | None = None,
    ) -> None:
        self._config = config
        self._repository = repository
        self._clock: Clock = clock or repository.clock or SystemClock()
        self._storage = config.settings.storage

    @property
    def database(self) -> Database:
        return self._repository.db

    # -- retention ----------------------------------------------------------

    def cleanup(self, *, dry_run: bool = False) -> CleanupReport:
        now = self._clock.now()
        today = local_date_of(now, self._config.timezone)
        article_cutoff = now - timedelta(days=self._storage.article_retention_days)
        history_cutoff = (today - timedelta(days=self._storage.article_retention_days)).isoformat()
        edition_cutoff: str | None = None
        if self._storage.edition_retention_days is not None:
            edition_cutoff = (
                today - timedelta(days=self._storage.edition_retention_days)
            ).isoformat()

        if dry_run:
            report = CleanupReport(
                dry_run=True,
                article_cutoff=format_utc(article_cutoff),
                articles=self._repository.count_articles_seen_before(article_cutoff),
                story_history=self._repository.count_story_history_before(history_cutoff),
                collection_runs=self._repository.count_collection_runs_before(article_cutoff),
                empty_clusters=self._repository.count_empty_clusters(),
                edition_cutoff=edition_cutoff,
                editions=(
                    self._repository.count_editions_before(edition_cutoff) if edition_cutoff else 0
                ),
            )
            logger.info("cleanup dry run finished", extra=report.to_dict())
            return report

        articles = self._repository.prune_articles(article_cutoff)
        empty_clusters = self._repository.prune_empty_clusters()
        history = self._repository.prune_story_history(history_cutoff)
        runs = self._repository.prune_collection_runs(article_cutoff)
        editions = self._repository.prune_editions(edition_cutoff) if edition_cutoff else 0
        report = CleanupReport(
            dry_run=False,
            article_cutoff=format_utc(article_cutoff),
            articles=articles,
            story_history=history,
            collection_runs=runs,
            empty_clusters=empty_clusters,
            edition_cutoff=edition_cutoff,
            editions=editions,
        )
        self.database.set_state("maintenance.last_cleanup_at", format_utc(now))
        logger.info("cleanup finished", extra=report.to_dict())
        return report

    # -- backup -------------------------------------------------------------

    def backup(self) -> BackupReport:
        now = self._clock.now()
        directory = Path(self._storage.backup_dir).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        target = self._unique_backup_path(directory, now)
        self.database.backup_to(target)
        schema_version = verify_database(target, clock=self._clock)
        pruned = self._prune_backups(directory)
        self.database.set_state("maintenance.last_backup_at", format_utc(now))
        self.database.set_state("maintenance.last_backup_path", str(target))
        report = BackupReport(
            path=str(target),
            size_bytes=target.stat().st_size,
            schema_version=schema_version,
            pruned=tuple(str(path) for path in pruned),
        )
        logger.info("backup finished", extra=report.to_dict())
        return report

    def _unique_backup_path(self, directory: Path, now: datetime) -> Path:
        stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
        candidate = directory / f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
        counter = 2
        while candidate.exists():
            candidate = directory / f"{BACKUP_PREFIX}{stamp}-{counter}{BACKUP_SUFFIX}"
            counter += 1
        return candidate

    def _prune_backups(self, directory: Path) -> tuple[Path, ...]:
        backups = sorted(
            (path for path in directory.glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}") if path.is_file()),
            key=lambda path: (path.stat().st_mtime_ns, path.name),
        )
        excess = len(backups) - self._storage.backup_retention
        if excess <= 0:
            return ()
        removed: list[Path] = []
        for path in backups[:excess]:
            try:
                path.unlink()
            except OSError as exc:
                logger.warning(
                    "could not remove old backup",
                    extra={"path": str(path), "error": str(exc)},
                )
                continue
            removed.append(path)
        return tuple(removed)

    # -- restore ------------------------------------------------------------

    def restore(self, backup_path: str | Path, *, confirm: bool) -> RestoreReport:
        if not confirm:
            raise OperatorError(
                "restore replaces the live database; run it again with --confirm "
                "after stopping the service"
            )
        backup = Path(backup_path).expanduser()
        verify_database(backup, clock=self._clock)
        before = self.database.schema_version()
        self.database.restore_from(backup)
        applied = self.database.migrate()
        self.database.assert_current()
        after = self.database.schema_version()
        self.database.set_state("maintenance.last_restore_at", format_utc(self._clock.now()))
        self.database.set_state("maintenance.last_restore_path", str(backup))
        report = RestoreReport(
            path=str(backup),
            schema_before=before,
            schema_after=after,
            migrations_applied=applied,
        )
        logger.info("restore finished", extra=report.to_dict())
        return report


def verify_database(path: Path, *, clock: Clock | None = None) -> int:
    """Validate a SQLite file as a restorable Daily Intelligence database."""
    if not path.exists():
        raise StorageError(f"backup does not exist: {path}")
    if not path.is_file():
        raise StorageError(f"backup is not a regular file: {path}")
    database = Database(path, read_only=True, clock=clock)
    try:
        try:
            integrity = database.integrity_check()
            version = database.schema_version()
        except sqlite3.Error as exc:
            raise StorageError(f"backup is not a readable database: {path}: {exc}") from exc
        if integrity.lower() != "ok":
            raise StorageError(f"backup failed integrity check: {path}: {integrity}")
    finally:
        database.close()
    if version < 1:
        raise StorageError(
            f"backup has no Daily Intelligence schema (schema version {version}): {path}"
        )
    return version


__all__ = [
    "BACKUP_PREFIX",
    "BACKUP_SUFFIX",
    "BackupReport",
    "CleanupReport",
    "MaintenanceService",
    "RestoreReport",
    "verify_database",
]
