"""Durable Discord delivery.

The edition and its outbox are persisted before anything is sent. A message is
moved to ``sending`` before the HTTP call, so a crash leaves evidence instead of
silently duplicating a delivery. Outcomes that may have reached Discord
(``ambiguous``) are never resent automatically; an operator resolves them with
``reconcile-delivery``.

Exactly-once delivery is impossible with Discord webhooks and is not claimed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from daily_intelligence.configuration import (
    Configuration,
    Secrets,
    require_test_webhook,
    validate_publication_ready,
)
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import ConfigurationError, OperatorError, StorageError
from daily_intelligence.publishers.discord import (
    DeleteResult,
    DiscordWebhook,
    SendResult,
    payload_hash,
    test_payload,
)
from daily_intelligence.services.editions import (
    EditionService,
    outbox_rows,
    parse_edition_date,
)
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import format_utc, parse_utc

logger = logging.getLogger(__name__)

TERMINAL_STATES = frozenset({"confirmed", "deleted", "skipped", "ambiguous", "failed"})
RECONCILE_STATUSES = ("confirmed", "failed", "skipped", "retryable")


@dataclass(frozen=True)
class PublishReport:
    edition_id: str
    edition_date: str
    state: str
    confirmed: int
    retryable: int
    failed: int
    ambiguous: int
    skipped: int
    pending: int
    attempts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "edition_date": self.edition_date,
            "state": self.state,
            "messages": {
                "confirmed": self.confirmed,
                "retryable": self.retryable,
                "failed": self.failed,
                "ambiguous": self.ambiguous,
                "skipped": self.skipped,
                "pending": self.pending,
            },
            "attempts": self.attempts,
        }


@dataclass(frozen=True)
class ReconcileResult:
    message_id: str
    previous_state: str
    state: str
    edition_id: str
    edition_state: str


@dataclass(frozen=True)
class MessageCleanupReport:
    """Result of a webhook message retention pass."""

    dry_run: bool
    cutoff: str
    eligible: int
    deleted: int
    failed: int
    skipped: int
    skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "cutoff": self.cutoff,
            "eligible": self.eligible,
            "deleted": self.deleted,
            "failed": self.failed,
            "skipped": self.skipped,
            "skipped_reason": self.skipped_reason,
        }


class PublishingService:
    def __init__(
        self,
        config: Configuration,
        repository: Repository,
        secrets: Secrets,
        *,
        clock: Clock | None = None,
        transport: httpx.BaseTransport | None = None,
        webhook_factory: Callable[[str], DiscordWebhook] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._config = config
        self._repository = repository
        self._secrets = secrets
        self._clock: Clock = clock or repository.clock or SystemClock()
        self._transport = transport
        self._webhook_factory = webhook_factory
        self._sleep = sleep or time.sleep

    # -- publication --------------------------------------------------------

    def publish_edition(
        self,
        edition_date: str,
        *,
        confirm: bool,
        now: datetime | None = None,
        deadline: datetime | None = None,
    ) -> PublishReport:
        if not confirm:
            raise OperatorError(
                "publishing requires --confirm; preview the edition first and "
                "verify the destination channel"
            )
        validate_publication_ready(self._config, self._secrets)
        if self._secrets.webhook_url is None:  # pragma: no cover - validated above
            raise ConfigurationError("no production webhook is configured")

        published_at = now or self._clock.now()
        date_text = parse_edition_date(edition_date).isoformat()
        edition_service = EditionService(self._config, self._repository, clock=self._clock)

        edition = self._repository.edition_by_date(date_text)
        if edition is None:
            edition = edition_service.prepare(now=published_at, edition_date=date_text).edition
        if edition["state"] == "published":
            raise OperatorError(
                f"edition {date_text} is already published; a confirmed delivery is never repeated"
            )

        self._recover_sending(edition["id"], published_at)
        messages = self._ensure_outbox(edition, edition_service)
        self._repository.set_edition_state(edition["id"], state="publishing", now=published_at)

        attempts = 0
        with self._open_webhook(self._secrets.webhook_url) as webhook:
            for message in messages:
                if str(message["state"]) in TERMINAL_STATES or str(message["state"]) == "sending":
                    continue
                attempts += self._deliver(message, webhook, deadline=deadline)

        state = self._finalize(edition["id"], self._clock.now())
        final_messages = self._repository.outbox(edition["id"])
        report = PublishReport(
            edition_id=str(edition["id"]),
            edition_date=date_text,
            state=state,
            confirmed=_count(final_messages, "confirmed"),
            retryable=_count(final_messages, "retryable"),
            failed=_count(final_messages, "failed"),
            ambiguous=_count(final_messages, "ambiguous"),
            skipped=_count(final_messages, "skipped"),
            pending=_count(final_messages, "pending"),
            attempts=attempts,
        )
        logger.info(
            "edition delivery finished",
            extra={
                "edition_id": report.edition_id,
                "edition_date": report.edition_date,
                "state": report.state,
                "confirmed": report.confirmed,
                "ambiguous": report.ambiguous,
                "failed": report.failed,
                "attempts": report.attempts,
            },
        )
        return report

    def recover_startup(self, *, now: datetime | None = None) -> int:
        """Mark interrupted sends ambiguous and settle editions left publishing."""
        recovered_at = now or self._clock.now()
        interrupted = self._repository.messages_in_states(["sending"])
        for message in interrupted:
            self._repository.update_message(
                str(message["id"]),
                state="ambiguous",
                now=recovered_at,
                last_error="process interrupted during send; reconcile manually",
            )
        if interrupted:
            logger.warning(
                "marked interrupted deliveries ambiguous",
                extra={"count": len(interrupted)},
            )
        for edition in self._repository.editions_in_states(["publishing"]):
            self._finalize(str(edition["id"]), recovered_at)
        return len(interrupted)

    # -- message retention --------------------------------------------------

    def cleanup_messages(
        self,
        *,
        now: datetime | None = None,
        dry_run: bool = False,
        confirm: bool = False,
    ) -> MessageCleanupReport:
        """Delete this webhook's own messages older than the configured window.

        Failed deletions leave the local row ``confirmed`` so a later pass can
        retry them. Successful deletions become ``deleted`` and are never
        retried. A dry run (or a call without ``confirm``) only counts candidates.
        """
        checked_at = now or self._clock.now()
        days = self._config.settings.publication.discord.message_retention_days
        cutoff = checked_at - timedelta(days=days)
        eligible = self._repository.confirmed_messages_before(cutoff)
        url = self._secrets.webhook_url

        skipped_reason: str | None = None
        if url is None:
            skipped_reason = "no production webhook is configured"
        elif dry_run:
            skipped_reason = "dry run"
        elif not confirm:
            skipped_reason = "confirmation required"

        deleted = 0
        failed = 0
        if url is not None and not dry_run and confirm:
            with self._open_webhook(url) as webhook:
                for row in eligible:
                    result: DeleteResult = webhook.delete(str(row["discord_message_id"]))
                    if result.outcome == "confirmed":
                        self._repository.update_message(
                            str(row["id"]), state="deleted", now=checked_at
                        )
                        deleted += 1
                    else:
                        failed += 1
                        logger.warning(
                            "could not delete old Discord message",
                            extra={
                                "message_id": str(row["id"]),
                                "outcome": result.outcome,
                                "error": result.error_message,
                            },
                        )

        report = MessageCleanupReport(
            dry_run=dry_run,
            cutoff=format_utc(cutoff),
            eligible=len(eligible),
            deleted=deleted,
            failed=failed,
            skipped=0 if skipped_reason is None else len(eligible),
            skipped_reason=skipped_reason,
        )
        logger.info("discord message cleanup finished", extra=report.to_dict())
        return report

    # -- operator paths -----------------------------------------------------

    def reconcile(
        self,
        message_id: str,
        status: str,
        *,
        now: datetime | None = None,
    ) -> ReconcileResult:
        if status not in RECONCILE_STATUSES:
            raise OperatorError("reconcile status must be one of: " + ", ".join(RECONCILE_STATUSES))
        message = self._repository.message_by_id(message_id)
        if message is None:
            raise OperatorError(f"delivery message not found: {message_id}")
        reconciled_at = now or self._clock.now()
        previous = str(message["state"])

        next_attempt = reconciled_at if status == "retryable" else None
        sent_at = reconciled_at if status == "confirmed" else None
        note = None if status == "confirmed" else f"operator set state to {status}"
        self._repository.update_message(
            message_id,
            state=status,
            now=reconciled_at,
            next_attempt_at=next_attempt,
            last_error=note,
            increment_attempts=True,
            sent_at=sent_at,
        )
        self._repository.record_attempt(
            message_id,
            attempt_number=int(message["attempt_count"]) + 1,
            outcome=f"reconciled:{status}",
            started_at=reconciled_at,
            finished_at=reconciled_at,
            error_message=f"operator reconciliation to {status}",
        )
        edition_id = str(message["edition_id"])
        edition_state = self._finalize(edition_id, reconciled_at)
        logger.info(
            "delivery reconciled",
            extra={
                "message_id": message_id,
                "previous_state": previous,
                "state": status,
                "edition_state": edition_state,
            },
        )
        return ReconcileResult(
            message_id=message_id,
            previous_state=previous,
            state=status,
            edition_id=edition_id,
            edition_state=edition_state,
        )

    def test_webhook(self, *, confirm: bool, now: datetime | None = None) -> SendResult:
        """Send one harmless message to the *test* webhook only."""
        return send_test_webhook(
            self._config,
            self._secrets,
            confirm=confirm,
            now=now,
            clock=self._clock,
            transport=self._transport,
            webhook_factory=self._webhook_factory,
            sleep=self._sleep,
        )

    # -- internals ----------------------------------------------------------

    def _open_webhook(self, url: str) -> DiscordWebhook:
        return _open_webhook(
            self._config,
            url,
            transport=self._transport,
            webhook_factory=self._webhook_factory,
        )

    def _ensure_outbox(
        self, edition: dict[str, Any], edition_service: EditionService
    ) -> tuple[dict[str, Any], ...]:
        edition_id = str(edition["id"])
        existing = self._repository.outbox(edition_id)
        if not existing:
            expected = edition_service.expected_messages(str(edition["edition_date"]))
            if not expected:
                raise StorageError(f"edition {edition_id} has no renderable messages")
            self._repository.insert_outbox(
                edition_id,
                outbox_rows(edition_id, expected),
                now=parse_utc(edition["prepared_at"]),
            )
            existing = self._repository.outbox(edition_id)
        if not existing:
            raise StorageError(f"outbox for {edition_id} is empty; refusing to publish")
        indices = [int(row["message_index"]) for row in existing]
        if indices != list(range(len(existing))):
            raise StorageError(f"outbox ordering for {edition_id} is inconsistent")
        for row in existing:
            try:
                payload = json.loads(str(row["payload_json"]))
            except ValueError as exc:
                raise StorageError(
                    f"outbox payload for {edition_id} message {row['message_index']} "
                    "is not valid JSON"
                ) from exc
            if payload_hash(payload) != str(row["payload_hash"]):
                raise StorageError(
                    f"outbox payload for {edition_id} message {row['message_index']} "
                    "does not match its stored hash; refusing to publish"
                )
        return existing

    def _recover_sending(self, edition_id: str, now: datetime) -> None:
        for message in self._repository.outbox(edition_id):
            if str(message["state"]) == "sending":
                self._repository.update_message(
                    str(message["id"]),
                    state="ambiguous",
                    now=now,
                    last_error="process interrupted during send; reconcile manually",
                )

    def _deliver(
        self,
        message: dict[str, Any],
        webhook: DiscordWebhook,
        *,
        deadline: datetime | None,
    ) -> int:
        message_id = str(message["id"])
        max_attempts = self._config.settings.publication.discord.max_retries + 1
        attempts = 0
        current = message
        while int(current["attempt_count"]) < max_attempts:
            if deadline is not None and self._clock.now() >= deadline:
                self._repository.update_message(
                    message_id,
                    state="retryable",
                    now=self._clock.now(),
                    next_attempt_at=deadline,
                    last_error="recovery deadline reached before the next attempt",
                )
                break
            attempt_number = int(current["attempt_count"]) + 1
            started_at = self._clock.now()
            # Persist the intent *before* the network call.
            self._repository.update_message(
                message_id,
                state="sending",
                now=started_at,
                next_attempt_at=None,
                last_error=None,
                increment_attempts=True,
            )
            try:
                payload = json.loads(str(current["payload_json"]))
            except ValueError:
                self._repository.update_message(
                    message_id,
                    state="failed",
                    now=self._clock.now(),
                    last_error="stored payload is not valid JSON",
                )
                break
            result = webhook.send(payload)
            finished_at = self._clock.now()
            attempts += 1
            self._repository.record_attempt(
                message_id,
                attempt_number=attempt_number,
                outcome=result.outcome,
                started_at=started_at,
                finished_at=finished_at,
                status_code=result.status_code,
                error_class=result.error_class,
                error_message=result.error_message,
                retry_after_seconds=result.retry_after_seconds,
            )

            if result.outcome == "confirmed":
                self._repository.update_message(
                    message_id,
                    state="confirmed",
                    now=finished_at,
                    discord_message_id=result.discord_message_id,
                    next_attempt_at=None,
                    last_error=None,
                    sent_at=finished_at,
                )
                return attempts
            if result.outcome == "ambiguous":
                self._repository.update_message(
                    message_id,
                    state="ambiguous",
                    now=finished_at,
                    next_attempt_at=None,
                    last_error=result.error_message or "delivery state unknown",
                )
                return attempts
            if result.outcome == "failed":
                self._repository.update_message(
                    message_id,
                    state="failed",
                    now=finished_at,
                    next_attempt_at=None,
                    last_error=result.error_message or "Discord rejected the message",
                )
                return attempts

            delay = self._retry_delay(message_id, attempt_number, result.retry_after_seconds)
            next_attempt_at = finished_at + timedelta(seconds=delay)
            if attempt_number >= max_attempts:
                self._repository.update_message(
                    message_id,
                    state="failed",
                    now=finished_at,
                    next_attempt_at=None,
                    last_error=(result.error_message or "retryable failure")
                    + " (retry budget exhausted)",
                )
                return attempts
            if deadline is not None and next_attempt_at >= deadline:
                self._repository.update_message(
                    message_id,
                    state="retryable",
                    now=finished_at,
                    next_attempt_at=next_attempt_at,
                    last_error=result.error_message or "retryable failure",
                )
                return attempts
            self._repository.update_message(
                message_id,
                state="retryable",
                now=finished_at,
                next_attempt_at=next_attempt_at,
                last_error=result.error_message or "retryable failure",
            )
            self._sleep(delay)
            refreshed = self._repository.message_by_id(message_id)
            if refreshed is None:  # pragma: no cover - defensive
                break
            current = refreshed
        return attempts

    def _retry_delay(
        self, message_id: str, attempt_number: int, retry_after: float | None
    ) -> float:
        return retry_delay(self._config, message_id, attempt_number, retry_after)

    def _finalize(self, edition_id: str, now: datetime) -> str:
        messages = self._repository.outbox(edition_id)
        states = [str(message["state"]) for message in messages]
        if states and all(state in {"confirmed", "skipped"} for state in states):
            state = "published"
        elif any(state == "confirmed" for state in states):
            state = "partial"
        else:
            state = "failed"
        delivered = any(state == "confirmed" for state in states)
        self._repository.set_edition_state(
            edition_id,
            state=state,
            now=now,
            published_at=now if delivered else None,
        )
        return state


def retry_delay(
    config: Configuration,
    message_id: str,
    attempt_number: int,
    retry_after: float | None,
) -> float:
    """Deterministic exponential backoff with deterministic jitter."""
    discord = config.settings.publication.discord
    exponent = max(attempt_number - 1, 0)
    delay = min(discord.retry_max_seconds, discord.retry_base_seconds * (2**exponent))
    digest = hashlib.sha256(f"{message_id}|{attempt_number}".encode()).digest()
    fraction = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    delay *= 1.0 + 0.25 * fraction
    if retry_after is not None:
        delay = max(delay, retry_after)
    return max(delay, 0.0)


def _open_webhook(
    config: Configuration,
    url: str,
    *,
    transport: httpx.BaseTransport | None,
    webhook_factory: Callable[[str], DiscordWebhook] | None,
) -> DiscordWebhook:
    if webhook_factory is not None:
        return webhook_factory(url)
    return DiscordWebhook(
        url,
        timeout_seconds=config.settings.publication.discord.request_timeout_seconds,
        transport=transport,
    )


def send_test_webhook(
    config: Configuration,
    secrets: Secrets,
    *,
    confirm: bool,
    now: datetime | None = None,
    clock: Clock | None = None,
    transport: httpx.BaseTransport | None = None,
    webhook_factory: Callable[[str], DiscordWebhook] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> SendResult:
    """Send one harmless message to the *test* webhook only."""
    if not confirm:
        raise OperatorError("test-webhook requires --confirm")
    url = require_test_webhook(config, secrets)
    current = clock or SystemClock()
    sent_at = now or current.now()
    payload = test_payload(
        app_name=config.settings.app.name,
        username=config.settings.publication.discord.username,
        now=sent_at,
    )
    sleeper = sleep or time.sleep
    max_attempts = config.settings.publication.discord.max_retries + 1
    result = SendResult("retryable")
    with _open_webhook(
        config, url, transport=transport, webhook_factory=webhook_factory
    ) as webhook:
        for attempt in range(1, max_attempts + 1):
            result = webhook.send(payload)
            if result.outcome == "confirmed":
                return result
            if result.outcome != "retryable" or attempt >= max_attempts:
                return result
            sleeper(retry_delay(config, "test-webhook", attempt, result.retry_after_seconds))
    return result


def _count(messages: tuple[dict[str, Any], ...], state: str) -> int:
    return sum(1 for message in messages if str(message["state"]) == state)


__all__ = [
    "RECONCILE_STATUSES",
    "PublishReport",
    "PublishingService",
    "ReconcileResult",
    "retry_delay",
    "send_test_webhook",
]
