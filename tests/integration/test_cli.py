"""CLI exit codes and output, using a temporary database."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from daily_intelligence.cli import main
from daily_intelligence.database.db import Database


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DISCORD_WEBHOOK_URL",
        "DISCORD_TEST_WEBHOOK_URL",
        "DI_DATABASE_PATH",
        "DI_CONFIG_DIR",
    ):
        monkeypatch.delenv(name, raising=False)


def test_version_flag() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "validate-config" in capsys.readouterr().out


def test_validate_config_succeeds(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--config-dir", str(config_dir), "validate-config"]) == 0
    output = capsys.readouterr().out
    assert "Configuration OK" in output
    assert "disabled (safe)" in output


def test_validate_config_json(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--config-dir", str(config_dir), "validate-config", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["categories"]["enabled"] == 9
    assert payload["publication"]["enabled"] is False


def test_validate_config_armed_without_webhook_fails(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DI__PUBLICATION__ENABLED", "true")
    assert main(["--config-dir", str(config_dir), "validate-config"]) == 2


def test_healthcheck_missing_database(
    config_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DI_DATABASE_PATH", str(tmp_path / "missing.sqlite3"))
    assert main(["--config-dir", str(config_dir), "healthcheck"]) == 4
    assert "database does not exist" in capsys.readouterr().err


def test_healthcheck_on_migrated_database(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "news.sqlite3"
    database = Database(path)
    database.migrate()
    database.close()
    monkeypatch.setenv("DI_DATABASE_PATH", str(path))
    # No heartbeat yet: degraded, but not unhealthy.
    assert main(["--config-dir", str(config_dir), "healthcheck", "--json"]) == 0


def test_healthcheck_reports_bad_schema(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "news.sqlite3"
    Database(path).connect().close()
    monkeypatch.setenv("DI_DATABASE_PATH", str(path))
    assert main(["--config-dir", str(config_dir), "healthcheck"]) == 4


def test_stats_after_migration(
    config_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "news.sqlite3"
    database = Database(path)
    database.migrate()
    database.close()
    monkeypatch.setenv("DI_DATABASE_PATH", str(path))
    assert main(["--config-dir", str(config_dir), "stats"]) == 0
    output = capsys.readouterr().out
    assert "schema version : 3" in output


def test_stats_before_migration_fails(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "empty.sqlite3"
    Database(path).connect().close()
    monkeypatch.setenv("DI_DATABASE_PATH", str(path))
    assert main(["--config-dir", str(config_dir), "stats"]) == 1
