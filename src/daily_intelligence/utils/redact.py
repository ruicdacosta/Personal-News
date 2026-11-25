"""Secret redaction.

Webhook URLs are bearer credentials. They must never reach logs, exception
messages, the database or a committed file. Redaction is applied by the log
formatter and is also available for CLI error output.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Discord webhook URLs, including the token path segment.
    (
        re.compile(r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/[^\s\"'<>]+"),
        "https://discord.com/api/webhooks/" + REDACTED,
    ),
    # Discord bot tokens and generic bearer headers.
    (re.compile(r"(?i)\b(bot|bearer)\s+[A-Za-z0-9._\-]{20,}"), r"\1 " + REDACTED),
    # GitHub and common API token shapes.
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), REDACTED),
    # Sensitive query parameters on arbitrary URLs.
    (
        re.compile(r"(?i)([?&](?:token|key|secret|password|signature|sig|auth)=)[^&\s\"']+"),
        r"\1" + REDACTED,
    ),
)

_MAX_LOGGED_LENGTH = 4000


def redact(text: str) -> str:
    """Return ``text`` with known credential shapes replaced."""
    if not text:
        return text
    result = text
    for pattern, replacement in _PATTERNS:
        result = pattern.sub(replacement, result)
    if len(result) > _MAX_LOGGED_LENGTH:
        result = result[:_MAX_LOGGED_LENGTH] + "…[truncated]"
    return result


def redact_mapping(values: dict[str, object]) -> dict[str, object]:
    """Redact every string value in a shallow mapping."""
    return {
        key: redact(value) if isinstance(value, str) else value for key, value in values.items()
    }
