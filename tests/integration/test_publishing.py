"""Delivery state machine, retries, ambiguity, recovery and reconciliation."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from daily_intelligence.configuration import Configuration, Secrets
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import ConfigurationError, OperatorError, StorageError
from daily_intelligence.services.editions import EditionService
from daily_intelligence.services.publishing import PublishingService, send_test_webhook
from daily_intelligence.utils.clock import FrozenClock
from tests.conftest import FAKE_PRODUCTION_WEBHOOK, FAKE_TEST_WEBHOOK
from tests.integration.edition_support import (
    EDITION_DATE,
    NOW,
    armed_configuration,
    make_configuration,
    make_database,
    seed,
)

SECRETS = Secrets(webhook_url=FAKE_PRODUCTION_WEBHOOK, test_webhook_url=FAKE_TEST_WEBHOOK)


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    return make_configuration(config_dir)


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    return make_database(tmp_path, frozen_clock)


def _recorder(
    responses: list[httpx.Response | Exception],
) -> tuple[Callable[[httpx.Request], httpx.Response], list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        index = len(requests) - 1
        item = responses[index] if index < len(responses) else responses[-1]
        if isinstance(item, Exception):
            raise item
        return item

    return handler, requests


def _ok(index: int = 0) -> httpx.Response:
    return httpx.Response(200, json={"id": f"discord-{index}"})


def _service(
    config: Configuration,
    repository: Repository,
    handler: Callable[[httpx.Request], httpx.Response],
    clock: FrozenClock,
    *,
    secrets: Secrets = SECRETS,
    sleeps: list[float] | None = None,
) -> PublishingService:
    recorded = sleeps if sleeps is not None else []

    def sleeper(seconds: float) -> None:
        recorded.append(seconds)
        clock.advance(seconds=seconds)

    return PublishingService(
        config,
        repository,
        secrets,
        clock=clock,
        transport=httpx.MockTransport(handler),
        sleep=sleeper,
    )


def _prepare(
    config: Configuration, repository: Repository, clock: FrozenClock
) -> dict[str, object]:
    return EditionService(config, repository, clock=clock).prepare().edition


def test_publish_delivers_every_message_and_marks_published(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    handler, requests = _recorder([_ok(index) for index in range(len(outbox))])
    service = _service(config, repository, handler, frozen_clock)

    report = service.publish_edition(EDITION_DATE, confirm=True)

    assert report.state == "published"
    assert report.confirmed == len(outbox)
    assert report.ambiguous == 0
    assert report.failed == 0
    assert len(requests) == len(outbox)
    assert all(request.method == "POST" for request in requests)
    assert all(request.url.params["wait"] == "true" for request in requests)
    assert all(
        json.loads(request.content)["allowed_mentions"] == {"parse": []} for request in requests
    )

    stored = repository.edition_by_date(EDITION_DATE)
    assert stored is not None
    assert stored["state"] == "published"
    assert stored["published_at"] is not None
    messages = repository.outbox(str(edition["id"]))
    assert all(message["state"] == "confirmed" for message in messages)
    assert all(message["discord_message_id"] for message in messages)
    assert all(len(repository.delivery_attempts(str(message["id"]))) == 1 for message in messages)


def test_publish_requires_confirm(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    _prepare(config, repository, frozen_clock)
    handler, requests = _recorder([_ok()])
    service = _service(config, repository, handler, frozen_clock)

    with pytest.raises(OperatorError):
        service.publish_edition(EDITION_DATE, confirm=False)
    assert requests == []


def test_publish_requires_armed_publication(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    _prepare(configuration, repository, frozen_clock)
    handler, requests = _recorder([_ok()])
    service = _service(configuration, repository, handler, frozen_clock)

    with pytest.raises(ConfigurationError):
        service.publish_edition(EDITION_DATE, confirm=True)
    assert requests == []


def test_a_published_edition_is_never_repeated(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    handler, requests = _recorder([_ok(index) for index in range(len(outbox))])
    service = _service(config, repository, handler, frozen_clock)

    service.publish_edition(EDITION_DATE, confirm=True)
    sent = len(requests)
    with pytest.raises(OperatorError):
        service.publish_edition(EDITION_DATE, confirm=True)
    assert len(requests) == sent


def test_partial_delivery_and_reconciliation(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    assert len(outbox) == 1
    handler, requests = _recorder([httpx.Response(400, json={"message": "bad"})])
    service = _service(config, repository, handler, frozen_clock)

    report = service.publish_edition(EDITION_DATE, confirm=True)
    assert report.state == "failed"
    assert report.confirmed == 0
    assert report.failed == 1
    failed = next(
        message for message in repository.outbox(str(edition["id"])) if message["state"] == "failed"
    )

    sent = len(requests)
    again = service.publish_edition(EDITION_DATE, confirm=True)
    assert again.state == "failed"
    assert len(requests) == sent

    result = service.reconcile(str(failed["id"]), "confirmed")
    assert result.previous_state == "failed"
    assert result.state == "confirmed"
    assert result.edition_state == "published"
    assert repository.edition_by_date(EDITION_DATE)["state"] == "published"


def test_ambiguous_delivery_is_never_resent(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    assert len(outbox) == 1
    handler, requests = _recorder([httpx.Response(503)])
    service = _service(config, repository, handler, frozen_clock)

    report = service.publish_edition(EDITION_DATE, confirm=True)
    assert report.state == "failed"
    assert report.ambiguous == 1
    sent = len(requests)

    second = service.publish_edition(EDITION_DATE, confirm=True)
    assert second.state == "failed"
    assert len(requests) == sent


def test_crash_recovery_marks_sending_ambiguous(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    repository.update_message(str(outbox[0]["id"]), state="sending", now=NOW)
    repository.set_edition_state(str(edition["id"]), state="publishing", now=NOW)
    handler, requests = _recorder([_ok()])
    service = _service(config, repository, handler, frozen_clock)

    recovered = service.recover_startup()

    assert recovered == 1
    assert repository.message_by_id(str(outbox[0]["id"]))["state"] == "ambiguous"
    assert requests == []
    assert repository.edition_by_date(EDITION_DATE)["state"] == "failed"


def test_publish_recovers_sending_messages_without_resending_them(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    interrupted = outbox[0]
    repository.update_message(str(interrupted["id"]), state="sending", now=NOW)
    handler, requests = _recorder([_ok()])
    service = _service(config, repository, handler, frozen_clock)

    report = service.publish_edition(EDITION_DATE, confirm=True)

    assert report.state == "failed"
    assert repository.message_by_id(str(interrupted["id"]))["state"] == "ambiguous"
    assert len(requests) == 0


def test_retryable_failure_then_confirmed(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration, max_retries=2)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    responses: list[httpx.Response] = [httpx.Response(429, json={"retry_after": 0.01})]
    responses.extend(_ok(index) for index in range(len(outbox)))
    handler, requests = _recorder(responses)
    sleeps: list[float] = []
    service = _service(config, repository, handler, frozen_clock, sleeps=sleeps)

    report = service.publish_edition(EDITION_DATE, confirm=True)

    assert report.state == "published"
    assert len(requests) == len(outbox) + 1
    assert sleeps and sleeps[0] >= 0.01
    first = repository.message_by_id(str(outbox[0]["id"]))
    assert first["state"] == "confirmed"
    assert first["attempt_count"] == 2
    outcomes = [row["outcome"] for row in repository.delivery_attempts(str(outbox[0]["id"]))]
    assert outcomes == ["retryable", "confirmed"]


def test_retry_budget_exhaustion_marks_failed(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration, max_retries=1)
    repository = Repository(database, clock=frozen_clock)
    repository.sync_sources(config.sources)
    edition = _prepare(config, repository, frozen_clock)
    outbox = repository.outbox(str(edition["id"]))
    handler, requests = _recorder([httpx.Response(429, json={"retry_after": 0.0})])
    service = _service(config, repository, handler, frozen_clock)

    report = service.publish_edition(EDITION_DATE, confirm=True)

    assert report.state == "failed"
    assert report.failed == len(outbox)
    assert len(requests) == 2 * len(outbox)
    assert all(message["state"] == "failed" for message in repository.outbox(str(edition["id"])))


def test_outbox_tampering_is_refused(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    edition = _prepare(config, repository, frozen_clock)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE delivery_messages SET payload_hash = 'tampered' WHERE edition_id = ?",
            (edition["id"],),
        )
    handler, requests = _recorder([_ok()])
    service = _service(config, repository, handler, frozen_clock)

    with pytest.raises(StorageError):
        service.publish_edition(EDITION_DATE, confirm=True)
    assert requests == []


def test_reconcile_rejects_unknown_message_and_status(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    _prepare(config, repository, frozen_clock)
    service = _service(config, repository, lambda request: _ok(), frozen_clock)

    with pytest.raises(OperatorError):
        service.reconcile("missing", "confirmed")
    with pytest.raises(OperatorError):
        service.reconcile("missing", "bogus")


def test_test_webhook_uses_only_the_test_url(
    configuration: Configuration,
    frozen_clock: FrozenClock,
) -> None:
    handler, requests = _recorder([_ok()])
    result = send_test_webhook(
        configuration,
        SECRETS,
        confirm=True,
        clock=frozen_clock,
        transport=httpx.MockTransport(handler),
        sleep=lambda seconds: None,
    )

    assert result.outcome == "confirmed"
    assert len(requests) == 1
    assert str(requests[0].url).startswith(FAKE_TEST_WEBHOOK)
    assert not str(requests[0].url).startswith(FAKE_PRODUCTION_WEBHOOK)
    payload = json.loads(requests[0].content)
    assert payload["allowed_mentions"] == {"parse": []}
    assert "test" in payload["content"].lower()


def test_test_webhook_requires_confirm(
    configuration: Configuration,
) -> None:
    handler, requests = _recorder([_ok()])
    with pytest.raises(OperatorError):
        send_test_webhook(
            configuration,
            SECRETS,
            confirm=False,
            transport=httpx.MockTransport(handler),
        )
    assert requests == []


def test_test_webhook_requires_a_test_secret(
    configuration: Configuration,
) -> None:
    with pytest.raises(ConfigurationError):
        send_test_webhook(
            configuration,
            Secrets(webhook_url=FAKE_PRODUCTION_WEBHOOK),
            confirm=True,
            transport=httpx.MockTransport(lambda request: _ok()),
        )


def _published_message(
    config: Configuration,
    repository: Repository,
    clock: FrozenClock,
) -> dict[str, object]:
    edition = _prepare(config, repository, clock)
    handler, _ = _recorder([_ok()])
    _service(config, repository, handler, clock).publish_edition(EDITION_DATE, confirm=True)
    return repository.outbox(str(edition["id"]))[0]


def test_cleanup_messages_deletes_old_confirmed_messages(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    message = _published_message(config, repository, frozen_clock)
    frozen_clock.advance(days=8)
    handler, requests = _recorder([httpx.Response(204)])

    report = _service(config, repository, handler, frozen_clock).cleanup_messages(confirm=True)

    assert report.eligible == 1
    assert report.deleted == 1
    assert report.failed == 0
    assert len(requests) == 1
    assert requests[0].method == "DELETE"
    assert requests[0].url.path.endswith("/messages/discord-0")
    assert repository.message_by_id(str(message["id"]))["state"] == "deleted"


def test_cleanup_messages_dry_run_never_deletes(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    message = _published_message(config, repository, frozen_clock)
    frozen_clock.advance(days=8)
    handler, requests = _recorder([])

    report = _service(config, repository, handler, frozen_clock).cleanup_messages(dry_run=True)

    assert report.eligible == 1
    assert report.deleted == 0
    assert report.skipped == 1
    assert requests == []
    assert repository.message_by_id(str(message["id"]))["state"] == "confirmed"


def test_cleanup_messages_keeps_confirmed_state_when_deletion_fails(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    config = armed_configuration(configuration)
    repository, _ = seed(config, database)
    message = _published_message(config, repository, frozen_clock)
    frozen_clock.advance(days=8)
    handler, _ = _recorder([httpx.Response(500)])

    report = _service(config, repository, handler, frozen_clock).cleanup_messages(confirm=True)

    assert report.eligible == 1
    assert report.deleted == 0
    assert report.failed == 1
    assert repository.message_by_id(str(message["id"]))["state"] == "confirmed"
