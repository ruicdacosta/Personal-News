"""Retention, online backup and restore."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from daily_intelligence.configuration import Configuration, StorageSection
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import OperatorError, StorageError
from daily_intelligence.services.editions import EditionService
from daily_intelligence.services.maintenance import MaintenanceService, verify_database
from daily_intelligence.utils.clock import FrozenClock
from daily_intelligence.utils.timeutil import format_utc
from tests.integration.edition_support import (
    NOW,
    make_configuration,
    make_database,
    seed,
)


def _configuration(config_dir: Path, tmp_path: Path, **storage: object) -> Configuration:
    base = make_configuration(config_dir)
    values: dict[str, object] = {
        "database_path": str(tmp_path / "news.sqlite3"),
        "backup_dir": str(tmp_path / "backups"),
        "backup_retention": 7,
    }
    values.update(storage)
    settings = base.settings.model_copy(update={"storage": StorageSection.model_validate(values)})
    return replace(base, settings=settings)


@pytest.fixture
def configuration(config_dir: Path, tmp_path: Path) -> Configuration:
    return _configuration(config_dir, tmp_path)


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    return make_database(tmp_path, frozen_clock)


def _prepare_edition(
    configuration: Configuration, repository: Repository, clock: FrozenClock
) -> dict[str, object]:
    return EditionService(configuration, repository, clock=clock).prepare().edition


def test_cleanup_dry_run_reports_without_deleting(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = seed(configuration, database)
    nasa_id = ids["Research team maps lunar surface from orbit"]
    with database.transaction() as connection:
        connection.execute(
            "UPDATE articles SET last_seen_at = ? WHERE id = ?",
            (format_utc(NOW - timedelta(days=200)), nasa_id),
        )
    _prepare_edition(configuration, repository, frozen_clock)

    report = MaintenanceService(configuration, repository, clock=frozen_clock).cleanup(dry_run=True)

    assert report.dry_run is True
    assert report.articles == 1
    assert report.editions == 0
    assert database.connect().execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"] == 3


def test_cleanup_prunes_articles_but_keeps_edition_snapshots_and_delivery(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = seed(configuration, database)
    nasa_id = ids["Research team maps lunar surface from orbit"]
    with database.transaction() as connection:
        connection.execute(
            "UPDATE articles SET last_seen_at = ? WHERE id = ?",
            (format_utc(NOW - timedelta(days=200)), nasa_id),
        )
    edition = _prepare_edition(configuration, repository, frozen_clock)
    outbox_before = len(repository.outbox(str(edition["id"])))

    report = MaintenanceService(configuration, repository, clock=frozen_clock).cleanup()

    assert report.articles == 1
    connection = database.connect()
    assert connection.execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"] == 2
    snapshots = repository.edition_articles(str(edition["id"]))
    assert len(snapshots) == 2
    assert sum(1 for row in snapshots if row["article_id"] is None) == 1
    assert all(row["title_snapshot"] for row in snapshots)
    assert len(repository.outbox(str(edition["id"]))) == outbox_before
    assert connection.execute("SELECT COUNT(*) AS n FROM story_history").fetchone()["n"] == 2


def test_cleanup_honours_explicit_edition_retention(
    config_dir: Path,
    tmp_path: Path,
    frozen_clock: FrozenClock,
) -> None:
    configuration = _configuration(config_dir, tmp_path, edition_retention_days=30)
    database = make_database(tmp_path, frozen_clock)
    repository, _ = seed(configuration, database)
    edition = _prepare_edition(configuration, repository, frozen_clock)
    later = FrozenClock(NOW + timedelta(days=60))

    report = MaintenanceService(configuration, repository, clock=later).cleanup()

    assert report.edition_cutoff is not None
    assert report.editions == 1
    assert database.connect().execute("SELECT COUNT(*) AS n FROM editions").fetchone()["n"] == 0
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM edition_articles").fetchone()["n"]
        == 0
    )
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM delivery_messages").fetchone()["n"]
        == 0
    )
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM story_history").fetchone()["n"] == 2
    )
    assert edition["id"]


def test_backup_is_consistent_and_verifiable(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    report = MaintenanceService(configuration, repository, clock=frozen_clock).backup()

    path = Path(report.path)
    assert path.exists()
    assert path.stat().st_size > 0
    assert report.schema_version == 2
    assert verify_database(path) == 2
    assert path.parent == Path(configuration.settings.storage.backup_dir)


def test_backup_retention_keeps_the_newest_files(
    config_dir: Path,
    tmp_path: Path,
    frozen_clock: FrozenClock,
) -> None:
    configuration = _configuration(config_dir, tmp_path, backup_retention=2)
    database = make_database(tmp_path, frozen_clock)
    repository, _ = seed(configuration, database)
    service = MaintenanceService(configuration, repository, clock=frozen_clock)

    first = service.backup()
    frozen_clock.advance(seconds=1)
    second = service.backup()
    frozen_clock.advance(seconds=1)
    third = service.backup()

    assert third.pruned == (first.path,)
    remaining = sorted(
        path.name for path in Path(configuration.settings.storage.backup_dir).glob("*.sqlite3")
    )
    assert remaining == sorted([Path(second.path).name, Path(third.path).name])


def test_restore_requires_confirmation(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    tmp_path: Path,
) -> None:
    repository, _ = seed(configuration, database)
    service = MaintenanceService(configuration, repository, clock=frozen_clock)
    backup = service.backup()

    with pytest.raises(OperatorError):
        service.restore(backup.path, confirm=False)


def test_restore_replaces_the_live_database(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    service = MaintenanceService(configuration, repository, clock=frozen_clock)
    backup = service.backup()
    with database.transaction() as connection:
        connection.execute("DELETE FROM articles")
    assert database.connect().execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"] == 0

    report = service.restore(backup.path, confirm=True)

    assert report.schema_before == 2
    assert report.schema_after == 2
    assert database.connect().execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"] == 3
    assert database.get_state("maintenance.last_restore_at") is not None


def test_restore_rejects_invalid_files(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    tmp_path: Path,
) -> None:
    repository, _ = seed(configuration, database)
    service = MaintenanceService(configuration, repository, clock=frozen_clock)
    invalid = tmp_path / "not-a-database.sqlite3"
    invalid.write_text("this is not sqlite", encoding="utf-8")

    with pytest.raises(StorageError):
        service.restore(invalid, confirm=True)


def test_restore_refuses_the_live_database(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    service = MaintenanceService(configuration, repository, clock=frozen_clock)

    with pytest.raises(StorageError):
        service.restore(database.path, confirm=True)
