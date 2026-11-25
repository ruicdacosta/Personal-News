"""Credential redaction tests."""

from __future__ import annotations

from daily_intelligence.utils.redact import REDACTED, redact

WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz012345"


def test_webhook_url_is_redacted() -> None:
    result = redact(f"posting to {WEBHOOK} now")
    assert WEBHOOK not in result
    assert REDACTED in result


def test_webhook_url_in_exception_text_is_redacted() -> None:
    message = f"HTTPStatusError: 401 for url '{WEBHOOK}'"
    assert "abcdefghijklmnop" not in redact(message)


def test_bearer_and_bot_tokens_are_redacted() -> None:
    assert "supersecretvalue1234567890" not in redact(
        "Authorization: Bearer supersecretvalue1234567890"
    )
    assert "supersecretvalue1234567890" not in redact(
        "Authorization: Bot supersecretvalue1234567890"
    )


def test_github_and_api_tokens_are_redacted() -> None:
    assert "ghp_" not in redact("token ghp_abcdefghijklmnopqrstuvwxyz0123456789")
    assert "sk-" not in redact("key sk-abcdefghijklmnopqrstuvwxyz012345")


def test_sensitive_query_parameters_are_redacted() -> None:
    result = redact("https://example.org/feed?token=abc123&page=2")
    assert "abc123" not in result
    assert "page=2" in result


def test_plain_text_is_unchanged() -> None:
    assert redact("A normal log line about 3 articles") == "A normal log line about 3 articles"


def test_very_long_messages_are_truncated() -> None:
    result = redact("x" * 10_000)
    assert len(result) < 5_000
    assert result.endswith("[truncated]")
