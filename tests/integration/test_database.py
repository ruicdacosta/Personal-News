"""SQLite migrations, transactions, constraints and backup tests."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from daily_intelligence.configuration import load_config
from daily_intelligence.database.db import Database, discover_migrations, split_statements
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import StorageError
from daily_intelligence.utils.clock import FrozenClock
from daily_intelligence.utils.timeutil import format_utc


def test_migrate_empty_database(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    applied = database.migrate()
    assert applied == (1, 2, 3)
    assert database.schema_version() == 3
    rows = (
        database.connect()
        .execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
        .fetchall()
    )
    tables = {row["name"] for row in rows}
    assert {
        "articles",
        "article_occurrences",
        "editions",
        "delivery_messages",
        "story_history",
        "operational_state",
        "schema_migrations",
    } <= tables
    database.close()


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    assert database.migrate() == ()
    assert database.schema_version() == 3
    database.close()


def test_modified_migration_is_detected(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    with database.transaction() as connection:
        connection.execute("UPDATE schema_migrations SET checksum = 'tampered' WHERE version = 1")
    with pytest.raises(StorageError, match="modified after being applied"):
        database.migrate()
    database.close()


def test_wal_mode_and_foreign_keys(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    mode = database.connect().execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    foreign_keys = database.connect().execute("PRAGMA foreign_keys").fetchone()[0]
    assert int(foreign_keys) == 1
    database.close()


def test_transaction_rolls_back(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    with pytest.raises(RuntimeError), database.transaction() as connection:
        connection.execute(
            "INSERT INTO operational_state (key, value, updated_at) VALUES (?, ?, ?)",
            ("rollback", "1", "2026-11-25T00:00:00Z"),
        )
        raise RuntimeError("boom")
    assert database.get_state("rollback") is None
    database.close()


def test_foreign_key_violation_is_rejected(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    with pytest.raises(sqlite3.IntegrityError), database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO article_categories (
                article_id, category_id, relevance, decision, config_version, created_at
            ) VALUES ('missing', 'ai', 0.5, 'accepted', 'test', '2026-11-25T00:00:00Z')
            """
        )
    database.close()


def test_backup_produces_an_independent_copy(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    database.set_state("hello", "world")
    target = tmp_path / "backups" / "snapshot.sqlite3"
    database.backup_to(target)
    copy = Database(target, read_only=True)
    assert copy.get_state("hello") == "world"
    assert copy.integrity_check() == "ok"
    copy.close()
    database.close()


def test_split_statements_ignores_comments() -> None:
    script = """
    -- a comment
    CREATE TABLE a (id INTEGER);
    -- another
    CREATE TABLE b (id INTEGER);
    """
    statements = split_statements(script)
    assert len(statements) == 2
    assert statements[0].startswith("CREATE TABLE a")


def test_migration_files_are_numbered_and_unique() -> None:
    migrations = discover_migrations()
    versions = [migration.version for migration in migrations]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)
    assert all(migration.checksum for migration in migrations)


def test_repository_sync_sources_upserts_and_disables(tmp_path: Path) -> None:
    config = load_config(Path(__file__).resolve().parents[2] / "config", environ={})
    clock = FrozenClock(datetime(2026, 11, 25, 6, 0, tzinfo=UTC))
    database = Database(tmp_path / "news.sqlite3", clock=clock)
    database.migrate()
    repository = Repository(database, clock=clock)

    repository.sync_sources(config.sources)
    assert set(repository.enabled_source_ids()) == {source.id for source in config.sources}

    subset = tuple(config.sources[:3])
    repository.sync_sources(subset)
    assert set(repository.enabled_source_ids()) == {source.id for source in subset}
    health = repository.health()
    assert set(health) == {source.id for source in config.sources}
    assert all(row.consecutive_failures == 0 for row in health.values())

    repository.sync_sources(config.sources)
    assert set(repository.enabled_source_ids()) == {source.id for source in config.sources}
    database.close()


def test_repository_collection_run_lifecycle(tmp_path: Path) -> None:
    clock = FrozenClock(datetime(2026, 11, 25, 6, 0, tzinfo=UTC))
    database = Database(tmp_path / "news.sqlite3", clock=clock)
    database.migrate()
    repository = Repository(database, clock=clock)
    repository.start_collection_run("run-1", "2026-11-25T06:00:00Z", "manual")
    repository.finish_collection_run(
        "run-1",
        outcome="ok",
        sources_attempted=3,
        sources_succeeded=2,
        sources_failed=1,
        sources_unchanged=0,
        entries_seen=40,
        articles_new=12,
        articles_updated=1,
    )
    runs = repository.recent_runs(5)
    assert len(runs) == 1
    assert runs[0].outcome == "ok"
    assert runs[0].articles_new == 12
    assert runs[0].finished_at == format_utc(clock.now())
    database.close()


def test_repository_ambiguous_messages(tmp_path: Path) -> None:
    database = Database(tmp_path / "news.sqlite3")
    database.migrate()
    repository = Repository(database)
    assert repository.ambiguous_messages() == ()
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO editions (
                id, edition_date, destination, destination_alias, cutoff_at, prepared_at,
                scheduled_publish_at, state, config_version, created_at, updated_at
            ) VALUES ('e1', '2026-11-25', 'discord', 'primary', '2026-11-25T06:55:00Z',
                      '2026-11-25T06:55:00Z', '2026-11-25T07:00:00Z', 'published', 'v',
                      '2026-11-25T06:55:00Z', '2026-11-25T07:00:00Z')
            """
        )
        connection.execute(
            """
            INSERT INTO delivery_messages (
                id, edition_id, message_index, kind, payload_json, payload_hash, state,
                created_at, updated_at
            ) VALUES ('m1', 'e1', 0, 'header', '{}', 'h', 'ambiguous',
                      '2026-11-25T07:00:00Z', '2026-11-25T07:00:00Z')
            """
        )
    messages = repository.ambiguous_messages()
    assert len(messages) == 1
    assert messages[0]["state"] == "ambiguous"
    database.close()
