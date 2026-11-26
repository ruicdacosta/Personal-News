"""CLI refusal paths and read-only preview/show behaviour."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from daily_intelligence.cli import main
from daily_intelligence.configuration import Configuration
from daily_intelligence.database.db import Database
from daily_intelligence.services.editions import EditionService
from daily_intelligence.utils.clock import FrozenClock
from tests.integration.edition_support import (
    EDITION_DATE,
    NOW,
    make_configuration,
    make_database,
    seed,
)


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    return make_configuration(config_dir)


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    return make_database(tmp_path, frozen_clock)


def _env(monkeypatch: pytest.MonkeyPatch, database: Database) -> None:
    monkeypatch.setenv("DI_DATABASE_PATH", str(database.path))
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("DISCORD_TEST_WEBHOOK_URL", raising=False)


def test_preview_is_side_effect_free_for_delivery(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(configuration, database)
    _env(monkeypatch, database)
    database.close()

    code = main(["--config-dir", str(config_dir), "preview", "--date", EDITION_DATE, "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["frozen"] is False
    assert payload["edition"]["story_count"] == 2
    assert payload["messages"]
    assert payload["messages"][0]["kind"] == "header"
    assert all(
        message["payload"]["allowed_mentions"] == {"parse": []} for message in payload["messages"]
    )

    reopened = Database(database.path)
    try:
        counts = (
            reopened.connect()
            .execute(
                "SELECT (SELECT COUNT(*) FROM editions) AS editions, "
                "(SELECT COUNT(*) FROM story_history) AS history, "
                "(SELECT COUNT(*) FROM delivery_messages) AS messages"
            )
            .fetchone()
        )
    finally:
        reopened.close()
    assert counts["editions"] == 0
    assert counts["history"] == 0
    assert counts["messages"] == 0


def test_show_edition_reports_outbox_state(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, _ = seed(configuration, database)
    edition = EditionService(configuration, repository, clock=frozen_clock).prepare().edition
    _env(monkeypatch, database)
    database.close()

    code = main(["--config-dir", str(config_dir), "show-edition", EDITION_DATE, "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["edition"]["id"] == edition["id"]
    assert payload["edition"]["state"] == "prepared"
    assert len(payload["articles"]) == 2
    assert payload["messages"][0]["state"] == "pending"


def test_reconcile_delivery_records_an_operator_decision(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, _ = seed(configuration, database)
    edition = EditionService(configuration, repository, clock=frozen_clock).prepare().edition
    outbox = repository.outbox(str(edition["id"]))
    repository.update_message(str(outbox[1]["id"]), state="failed", now=NOW)
    _env(monkeypatch, database)
    database.close()

    code = main(
        [
            "--config-dir",
            str(config_dir),
            "reconcile-delivery",
            str(outbox[1]["id"]),
            "--status",
            "confirmed",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["previous_state"] == "failed"
    assert payload["state"] == "confirmed"


def test_publish_refuses_without_confirm(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, _ = seed(configuration, database)
    EditionService(configuration, repository, clock=frozen_clock).prepare()
    _env(monkeypatch, database)
    database.close()

    code = main(["--config-dir", str(config_dir), "publish", "--date", EDITION_DATE])

    assert code == 3
    assert "confirm" in capsys.readouterr().err


def test_test_webhook_refuses_without_confirm(
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("DISCORD_TEST_WEBHOOK_URL", raising=False)

    code = main(["--config-dir", str(config_dir), "test-webhook"])

    assert code == 3
    assert "confirm" in capsys.readouterr().err
