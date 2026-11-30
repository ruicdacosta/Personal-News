"""Backup, cleanup and restore CLI commands."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from daily_intelligence.cli import main
from daily_intelligence.configuration import Configuration
from daily_intelligence.database.db import Database
from daily_intelligence.utils.clock import FrozenClock
from daily_intelligence.utils.timeutil import format_utc
from tests.integration.edition_support import NOW, make_configuration, make_database, seed


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    return make_configuration(config_dir)


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    return make_database(tmp_path, frozen_clock)


def _environment(monkeypatch: pytest.MonkeyPatch, database: Database, tmp_path: Path) -> None:
    monkeypatch.setenv("DI_DATABASE_PATH", str(database.path))
    monkeypatch.setenv("DI__STORAGE__BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("DISCORD_TEST_WEBHOOK_URL", raising=False)


def test_backup_cli_writes_a_verified_snapshot(
    configuration: Configuration,
    database: Database,
    config_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(configuration, database)
    _environment(monkeypatch, database, tmp_path)
    database.close()

    code = main(["--config-dir", str(config_dir), "backup", "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    path = Path(payload["path"])
    assert path.exists()
    assert payload["schema_version"] == 1
    assert payload["size_bytes"] > 0


def test_cleanup_cli_dry_run_then_real(
    configuration: Configuration,
    database: Database,
    config_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _repository, ids = seed(configuration, database)
    nasa_id = ids["Research team maps lunar surface from orbit"]
    with database.transaction() as connection:
        connection.execute(
            "UPDATE articles SET last_seen_at = ? WHERE id = ?",
            (format_utc(NOW - timedelta(days=200)), nasa_id),
        )
    _environment(monkeypatch, database, tmp_path)
    database.close()

    code = main(["--config-dir", str(config_dir), "cleanup", "--dry-run", "--json"])
    assert code == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True
    assert dry["articles"] == 1

    code = main(["--config-dir", str(config_dir), "cleanup", "--json"])
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["dry_run"] is False
    assert result["articles"] == 1

    reopened = Database(database.path)
    try:
        count = reopened.connect().execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"]
    finally:
        reopened.close()
    assert count == 2


def test_restore_cli_requires_confirmation_then_restores(
    configuration: Configuration,
    database: Database,
    config_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(configuration, database)
    _environment(monkeypatch, database, tmp_path)
    database.close()

    assert main(["--config-dir", str(config_dir), "backup", "--json"]) == 0
    backup_path = json.loads(capsys.readouterr().out)["path"]

    reopened = Database(database.path)
    try:
        with reopened.transaction() as connection:
            connection.execute("DELETE FROM articles")
    finally:
        reopened.close()

    code = main(["--config-dir", str(config_dir), "restore", backup_path])
    assert code == 3
    assert "confirm" in capsys.readouterr().err

    code = main(["--config-dir", str(config_dir), "restore", backup_path, "--confirm", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_before"] == 1
    assert payload["schema_after"] == 1

    reopened = Database(database.path)
    try:
        count = reopened.connect().execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"]
    finally:
        reopened.close()
    assert count == 3
