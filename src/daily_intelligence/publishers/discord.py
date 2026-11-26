"""Discord payload construction and webhook transport.

Payload building is pure and deterministic: the same edition always produces the
same JSON, which is why the outbox can store an immutable hash. Transport is
separate and injectable, so tests never touch the network.

Discord limits enforced here (per message): 2,000 characters of content, 10
embeds and 6,000 characters of embed text. Long categories are split across
several messages instead of truncating stories. Every payload sets
``allowed_mentions: {"parse": []}`` so feed text can never ping a user or role.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx

from daily_intelligence.processing.urls import domain_of, is_safe_link
from daily_intelligence.utils.timeutil import format_utc, humanize_age

MAX_CONTENT_CHARS = 2000
MAX_EMBEDS_PER_MESSAGE = 10
MAX_EMBED_TEXT_CHARS = 6000
MAX_TITLE_CHARS = 256
MAX_DESCRIPTION_CHARS = 4096
MAX_FIELD_NAME_CHARS = 256
MAX_FIELD_VALUE_CHARS = 1024
MAX_FOOTER_CHARS = 2048
MAX_ALTERNATE_LINKS = 3

DeliveryOutcome = Literal["confirmed", "retryable", "ambiguous", "failed"]

_MARKDOWN_SPECIAL = frozenset("\\*_~`|>[]()#")


@dataclass(frozen=True)
class DigestStory:
    title: str
    url: str
    source_name: str
    published_at: datetime
    description: str | None
    language: str | None
    is_preprint: bool
    alternate_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class DigestCategory:
    id: str
    name: str
    color: str
    order: int
    stories: tuple[DigestStory, ...]


@dataclass(frozen=True)
class DigestEdition:
    id: str
    edition_date: str
    story_count: int
    category_count: int
    source_healthy_count: int
    source_failed_count: int
    degraded: bool
    app_name: str = "Daily Intelligence"


@dataclass(frozen=True)
class DiscordMessage:
    message_index: int
    kind: Literal["header", "category"]
    category_id: str | None
    payload: dict[str, Any]
    payload_hash: str


@dataclass(frozen=True)
class SendResult:
    outcome: DeliveryOutcome
    status_code: int | None = None
    discord_message_id: str | None = None
    retry_after_seconds: float | None = None
    error_class: str | None = None
    error_message: str | None = None


def escape_markdown(text: str) -> str:
    """Escape Discord Markdown so feed text is rendered literally."""
    return "".join(f"\\{char}" if char in _MARKDOWN_SPECIAL else char for char in text)


def collapse_whitespace(text: str) -> str:
    return " ".join(text.split())


def truncate(text: str, limit: int) -> str:
    """Truncate to ``limit`` characters, adding an ellipsis when shortened."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    head = text[: limit - 1].rstrip("\\").rstrip()
    return f"{head}…"


def markdown_link(url: str, label: str) -> str:
    """Return a safe clickable link, or plain text when the URL is unsafe."""
    if not is_safe_link(url):
        return escape_markdown(label)
    encoded = (
        url.replace("\\", "%5C")
        .replace("(", "%28")
        .replace(")", "%29")
        .replace("<", "%3C")
        .replace(">", "%3E")
    )
    return f"[{escape_markdown(label)}]({encoded})"


def payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _color_value(color: str) -> int:
    try:
        return int(color.lstrip("#"), 16)
    except ValueError:  # pragma: no cover - configuration validates the pattern
        return 0x5865F2


def _embed_text_length(embed: dict[str, Any]) -> int:
    total = len(str(embed.get("title", ""))) + len(str(embed.get("description", "")))
    for field in embed.get("fields", []):
        total += len(str(field.get("name", ""))) + len(str(field.get("value", "")))
    footer = embed.get("footer")
    if isinstance(footer, dict):
        total += len(str(footer.get("text", "")))
    author = embed.get("author")
    if isinstance(author, dict):
        total += len(str(author.get("name", "")))
    return total


def _story_embed(
    story: DigestStory,
    *,
    color: str,
    edition_date: str,
    footer_prefix: str,
    now: datetime,
) -> dict[str, Any]:
    title = truncate(escape_markdown(collapse_whitespace(story.title)), MAX_TITLE_CHARS)

    alternate_parts: list[str] = []
    seen: set[str] = set()
    for url in story.alternate_urls:
        if len(alternate_parts) >= MAX_ALTERNATE_LINKS:
            break
        if not is_safe_link(url) or url in seen:
            continue
        seen.add(url)
        label = domain_of(url) or "source"
        alternate_parts.append(markdown_link(url, label))
    alternate_text = "\nAlso reported by: " + ", ".join(alternate_parts) if alternate_parts else ""

    preprint_text = "Preprint. " if story.is_preprint else ""
    description_budget = max(MAX_DESCRIPTION_CHARS - len(alternate_text) - len(preprint_text), 0)
    excerpt = truncate(
        escape_markdown(collapse_whitespace(story.description or "")), description_budget
    )
    description = f"{preprint_text}{excerpt}{alternate_text}".strip()

    fields: list[dict[str, Any]] = [
        {
            "name": "Source",
            "value": truncate(escape_markdown(story.source_name), MAX_FIELD_VALUE_CHARS),
            "inline": True,
        },
        {
            "name": "Age",
            "value": truncate(humanize_age(now - story.published_at), MAX_FIELD_VALUE_CHARS),
            "inline": True,
        },
    ]
    if story.language and story.language.lower() != "en":
        fields.append(
            {
                "name": "Language",
                "value": truncate(escape_markdown(story.language), MAX_FIELD_VALUE_CHARS),
                "inline": True,
            }
        )

    embed: dict[str, Any] = {
        "title": title,
        "color": _color_value(color),
        "timestamp": format_utc(story.published_at),
        "fields": fields,
        "footer": {
            "text": truncate(escape_markdown(f"{footer_prefix} · {edition_date}"), MAX_FOOTER_CHARS)
        },
    }
    if description:
        embed["description"] = description
    if is_safe_link(story.url):
        embed["url"] = story.url
    return embed


def _header_content(edition: DigestEdition) -> str:
    lines = [
        f"# {escape_markdown(edition.app_name)} — {edition.edition_date}",
        f"**{edition.story_count}** stories · **{edition.category_count}** categories",
        f"Edition `{escape_markdown(edition.id)}`",
        (f"Sources: {edition.source_healthy_count} healthy · {edition.source_failed_count} failed"),
    ]
    if edition.degraded:
        lines.append("⚠️ Degraded edition: some sources failed; coverage may be incomplete.")
    return truncate("\n".join(lines), MAX_CONTENT_CHARS)


def _message(
    index: int,
    *,
    kind: Literal["header", "category"],
    category_id: str | None,
    content: str,
    embeds: list[dict[str, Any]],
    username: str,
) -> DiscordMessage:
    payload: dict[str, Any] = {
        "content": truncate(content, MAX_CONTENT_CHARS),
        "allowed_mentions": {"parse": []},
        "username": username,
    }
    if embeds:
        payload["embeds"] = embeds
    return DiscordMessage(
        message_index=index,
        kind=kind,
        category_id=category_id,
        payload=payload,
        payload_hash=payload_hash(payload),
    )


def _shrink_embed(embed: dict[str, Any]) -> dict[str, Any]:
    """Make one embed fit the 6,000-character aggregate budget."""
    size = _embed_text_length(embed)
    if size <= MAX_EMBED_TEXT_CHARS:
        return embed
    overhead = size - len(str(embed.get("description", "")))
    budget = max(MAX_EMBED_TEXT_CHARS - overhead, 0)
    description = truncate(str(embed.get("description", "")), budget)
    shrunk = dict(embed)
    if description:
        shrunk["description"] = description
    else:
        shrunk.pop("description", None)
    return shrunk


def build_digest_messages(
    edition: DigestEdition,
    categories: tuple[DigestCategory, ...],
    *,
    footer_prefix: str,
    username: str,
    now: datetime,
) -> tuple[DiscordMessage, ...]:
    """Build the header plus one or more messages per non-empty category."""
    messages: list[DiscordMessage] = [
        _message(
            0,
            kind="header",
            category_id=None,
            content=_header_content(edition),
            embeds=[],
            username=username,
        )
    ]
    index = 1
    for category in sorted(categories, key=lambda item: item.order):
        if not category.stories:
            continue
        content = escape_markdown(category.name)
        embeds: list[dict[str, Any]] = []
        total_text = 0
        for story in category.stories:
            embed = _story_embed(
                story,
                color=category.color,
                edition_date=edition.edition_date,
                footer_prefix=footer_prefix,
                now=now,
            )
            size = _embed_text_length(embed)
            if size > MAX_EMBED_TEXT_CHARS:
                embed = _shrink_embed(embed)
                size = _embed_text_length(embed)
            if embeds and (
                len(embeds) >= MAX_EMBEDS_PER_MESSAGE or total_text + size > MAX_EMBED_TEXT_CHARS
            ):
                messages.append(
                    _message(
                        index,
                        kind="category",
                        category_id=category.id,
                        content=content,
                        embeds=embeds,
                        username=username,
                    )
                )
                index += 1
                embeds = []
                total_text = 0
            embeds.append(embed)
            total_text += size
        if embeds:
            messages.append(
                _message(
                    index,
                    kind="category",
                    category_id=category.id,
                    content=content,
                    embeds=embeds,
                    username=username,
                )
            )
            index += 1
    return tuple(messages)


def test_payload(*, app_name: str, username: str, now: datetime) -> dict[str, Any]:
    """A harmless payload used only by ``test-webhook``."""
    payload: dict[str, Any] = {
        "content": truncate(
            f"**{escape_markdown(app_name)} test message**\n"
            f"This is a test delivery from Daily Intelligence at {format_utc(now)}. "
            "No edition was published.",
            MAX_CONTENT_CHARS,
        ),
        "allowed_mentions": {"parse": []},
        "username": username,
    }
    return payload


class DiscordWebhook:
    """One webhook URL, one injectable HTTP client.

    Outcomes are classified conservatively: anything that may have reached
    Discord after transmission is ``ambiguous`` and must never be auto-resent.
    """

    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = url
        self._client = httpx.Client(
            timeout=timeout_seconds,
            transport=transport,
            follow_redirects=False,
        )

    def send(self, payload: dict[str, Any]) -> SendResult:
        try:
            response = self._client.post(self._url, params={"wait": "true"}, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            return SendResult(
                "retryable",
                error_class=type(exc).__name__,
                error_message="connection failed before the request was sent",
            )
        except (
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.ReadError,
            httpx.WriteError,
            httpx.RemoteProtocolError,
            httpx.ProtocolError,
        ) as exc:
            return SendResult(
                "ambiguous",
                error_class=type(exc).__name__,
                error_message="delivery state unknown after transmission",
            )
        except httpx.TimeoutException as exc:
            return SendResult(
                "ambiguous",
                error_class=type(exc).__name__,
                error_message="timed out after transmission",
            )
        except httpx.HTTPError as exc:
            return SendResult(
                "ambiguous",
                error_class=type(exc).__name__,
                error_message="transport error with unknown delivery state",
            )
        except ValueError as exc:
            return SendResult(
                "failed",
                error_class=type(exc).__name__,
                error_message="payload could not be encoded",
            )

        status = response.status_code
        if 200 <= status < 300:
            return SendResult(
                "confirmed",
                status_code=status,
                discord_message_id=_response_message_id(response),
            )
        if status == 429:
            return SendResult(
                "retryable",
                status_code=status,
                retry_after_seconds=_retry_after(response),
                error_class="RateLimited",
                error_message="Discord rate limit",
            )
        if status in {500, 502, 503, 504}:
            return SendResult(
                "ambiguous",
                status_code=status,
                error_class="ServerError",
                error_message=f"uncertain server response {status}",
            )
        if 500 <= status < 600:
            return SendResult(
                "retryable",
                status_code=status,
                error_class="ServerError",
                error_message=f"server response {status}",
            )
        if status == 408:
            return SendResult(
                "ambiguous",
                status_code=status,
                error_class="RequestTimeout",
                error_message="request timeout with unknown delivery state",
            )
        if 400 <= status < 500:
            return SendResult(
                "failed",
                status_code=status,
                error_class="ClientError",
                error_message=f"Discord rejected the message with status {status}",
            )
        return SendResult(
            "ambiguous",
            status_code=status,
            error_class="UnexpectedStatus",
            error_message=f"unexpected status {status}",
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> DiscordWebhook:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _response_message_id(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if isinstance(body, dict) and body.get("id") is not None:
        return str(body["id"])
    return None


def _retry_after(response: httpx.Response) -> float | None:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        value = body.get("retry_after")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(float(value), 0.0)
    header = response.headers.get("Retry-After")
    if header:
        try:
            return max(float(header), 0.0)
        except ValueError:
            return None
    return None


__all__ = [
    "MAX_CONTENT_CHARS",
    "MAX_EMBEDS_PER_MESSAGE",
    "MAX_EMBED_TEXT_CHARS",
    "DigestCategory",
    "DigestEdition",
    "DigestStory",
    "DiscordMessage",
    "DiscordWebhook",
    "SendResult",
    "build_digest_messages",
    "collapse_whitespace",
    "escape_markdown",
    "markdown_link",
    "payload_hash",
    "test_payload",
    "truncate",
]
