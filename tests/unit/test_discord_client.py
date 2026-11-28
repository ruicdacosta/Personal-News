"""Discord webhook transport classification using MockTransport only."""

from __future__ import annotations

import httpx
import pytest

from daily_intelligence.publishers.discord import DiscordWebhook

URL = (
    "https://discord.com/api/webhooks/123456789012345678/super-secret-token-value-abcdefghijklmnop"
)
PAYLOAD = {"content": "hello", "allowed_mentions": {"parse": []}}


def _webhook(handler) -> DiscordWebhook:  # type: ignore[no-untyped-def]
    return DiscordWebhook(URL, transport=httpx.MockTransport(handler))


def test_confirmed_captures_message_id_and_wait_flag() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "999888777"})

    with _webhook(handler) as webhook:
        result = webhook.send(PAYLOAD)

    assert result.outcome == "confirmed"
    assert result.status_code == 200
    assert result.discord_message_id == "999888777"
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert seen[0].url.params["wait"] == "true"
    assert str(seen[0].url).startswith(URL)


def test_2xx_without_json_is_still_confirmed() -> None:
    with _webhook(lambda request: httpx.Response(204)) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "confirmed"
    assert result.discord_message_id is None


def test_rate_limit_is_retryable_with_retry_after() -> None:
    with _webhook(
        lambda request: httpx.Response(429, json={"retry_after": 2.5, "global": False})
    ) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "retryable"
    assert result.status_code == 429
    assert result.retry_after_seconds == pytest.approx(2.5)


def test_retry_after_header_is_honoured() -> None:
    with _webhook(lambda request: httpx.Response(429, headers={"Retry-After": "3"})) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "retryable"
    assert result.retry_after_seconds == pytest.approx(3.0)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_uncertain_server_errors_are_ambiguous(status: int) -> None:
    with _webhook(lambda request: httpx.Response(status)) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "ambiguous"
    assert result.status_code == status


def test_other_server_error_is_retryable() -> None:
    with _webhook(lambda request: httpx.Response(507)) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "retryable"


def test_client_error_is_failed() -> None:
    with _webhook(lambda request: httpx.Response(400, json={"message": "bad"})) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "failed"
    assert result.status_code == 400


def test_delete_calls_the_webhook_message_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    with _webhook(handler) as webhook:
        result = webhook.delete("999888777")

    assert result.outcome == "confirmed"
    assert result.status_code == 204
    assert len(seen) == 1
    assert seen[0].method == "DELETE"
    assert str(seen[0].url) == f"{URL}/messages/999888777"


def test_delete_treats_404_as_already_gone() -> None:
    with _webhook(lambda request: httpx.Response(404)) as webhook:
        result = webhook.delete("999888777")
    assert result.outcome == "confirmed"
    assert result.status_code == 404


def test_delete_rate_limit_is_retryable() -> None:
    with _webhook(lambda request: httpx.Response(429)) as webhook:
        result = webhook.delete("999888777")
    assert result.outcome == "retryable"
    assert result.status_code == 429


def test_delete_rejects_an_unsafe_message_id() -> None:
    with _webhook(lambda request: httpx.Response(204)) as webhook:
        result = webhook.delete("123/456")
    assert result.outcome == "failed"
    assert "invalid" in str(result.error_message)


def test_connect_error_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with _webhook(handler) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "retryable"
    assert result.error_class == "ConnectError"


def test_read_timeout_is_ambiguous() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("late")

    with _webhook(handler) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "ambiguous"
    assert result.error_class == "ReadTimeout"


def test_unexpected_redirect_is_ambiguous() -> None:
    with _webhook(
        lambda request: httpx.Response(302, headers={"Location": "https://elsewhere.example"})
    ) as webhook:
        result = webhook.send(PAYLOAD)
    assert result.outcome == "ambiguous"


def test_errors_never_include_the_webhook_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"could not connect to {request.url}")

    with _webhook(handler) as webhook:
        result = webhook.send(PAYLOAD)
    rendered = f"{result.error_class} {result.error_message}"
    assert "super-secret-token" not in rendered
    assert "discord.com" not in rendered
