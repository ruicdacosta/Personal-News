"""Discord payload construction and webhook transport.

Payload building is pure and deterministic: the same edition always produces the
same JSON, which is why the outbox can store an immutable hash. Transport is
separate and injectable, so tests never touch the network.

One edition is one Discord message. The header lives in the message content and
each category gets its own coloured embed: stories are inline fields, two tiles
per row on desktop, with invisible spacer fields filling Discord's three-slot
inline row. Every tile carries a short category tag, clickable headline, compact
description (fifty words by default), source, age and timestamp. YouTube stories
are kept in a separate strip of small cards so their thumbnails survive; they are
not duplicated as tiles. If the edition is too large for Discord's hard limits,
the builder progressively shortens descriptions and metadata, then tries a
shared grid, instead of splitting the notification into several messages. Every
non-empty category keeps its own embed section in the final fallback layout.

Discord limits enforced here (per message): 2,000 characters of content, 10
embeds, 25 fields per embed and 6,000 characters of embed text. Every payload
sets ``allowed_mentions: {"parse": []}`` so feed text can never ping a user or
role.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import parse_qs, quote, urlparse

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
MAX_FIELDS_PER_EMBED = 25
# Discord shows three inline fields per row on desktop. Two are stories; the
# third is an invisible spacer, so the grid reads as two tiles per row.
INLINE_FIELDS_PER_ROW = 3
GRID_COLUMNS = 2
GRID_FIELDS_PER_EMBED = (MAX_FIELDS_PER_EMBED // INLINE_FIELDS_PER_ROW) * INLINE_FIELDS_PER_ROW
BLANK_FIELD_MARKER = "\u200b"
MAX_GRID_TAG_CHARS = 12
MAX_ALTERNATE_LINKS = 3
MAX_STORY_TITLE_CHARS = 140
MAX_STORY_SOURCE_CHARS = 32
MAX_STORY_DESCRIPTION_WORDS = 50

_CATEGORY_TAGS = {
    "international": "INTL",
    "portugal": "PT",
    "politics": "POL",
    "ai": "AI",
    "robotics": "ROBOT",
    "energy": "ENERGY",
    "scientific": "SCI",
    "football": "FOOT",
    "video_picks": "VIDEO",
}

DeliveryOutcome = Literal["confirmed", "retryable", "ambiguous", "failed"]
MessageKind = Literal["digest", "header", "category"]
Badge = Literal["new", "update"]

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
    image_url: str | None = None
    badge: Badge | None = None
    rank: int = 9999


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
    kind: MessageKind
    category_id: str | None
    payload: dict[str, Any]
    payload_hash: str


@dataclass(frozen=True)
class _StoryStyle:
    """How much detail one story line may carry in a single message."""

    description_words: int
    include_source: bool
    include_alternates: bool
    include_age: bool
    title_chars: int


# Tried in order until the whole edition fits one message. Alternate links and
# description words are trimmed first; source and age survive nearly to the end
# because they tell the reader what a bare headline is and how old it is.
_STORY_STYLES: tuple[_StoryStyle, ...] = (
    _StoryStyle(50, True, True, True, MAX_STORY_TITLE_CHARS),
    _StoryStyle(50, True, False, True, MAX_STORY_TITLE_CHARS),
    _StoryStyle(40, True, False, True, MAX_STORY_TITLE_CHARS),
    _StoryStyle(30, True, False, True, 120),
    _StoryStyle(20, True, False, True, 120),
    _StoryStyle(12, True, False, True, 100),
    _StoryStyle(8, True, False, True, 100),
    _StoryStyle(4, True, False, True, 100),
    _StoryStyle(0, True, False, True, 100),
    _StoryStyle(0, True, False, True, 80),
    _StoryStyle(0, False, False, True, 80),
    _StoryStyle(0, False, False, False, 60),
    _StoryStyle(0, False, False, False, 40),
)


@dataclass(frozen=True)
class _BuiltDigest:
    content: str
    embeds: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class SendResult:
    outcome: DeliveryOutcome
    status_code: int | None = None
    discord_message_id: str | None = None
    retry_after_seconds: float | None = None
    error_class: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class DeleteResult:
    """Outcome of deleting one message previously created by this webhook."""

    outcome: DeliveryOutcome
    status_code: int | None = None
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


def _youtube_thumbnail(url: str) -> str | None:
    """Return an ``hqdefault`` YouTube thumbnail for watch/shorts/youtu.be links."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        host = parsed.netloc.lower()
        if host in {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
            "music.youtube.com",
            "youtube-nocookie.com",
        }:
            parts = [part for part in parsed.path.split("/") if part]
            video_id = ""
            if parts and parts[0] == "shorts" and len(parts) > 1:
                video_id = parts[1]
            elif parts and parts[0] == "watch":
                query = parse_qs(parsed.query)
                video_id = (query.get("v") or [""])[0]
            if video_id:
                return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        if host in {"youtu.be", "www.youtu.be"}:
            video_id = parsed.path.lstrip("/").split("/")[0]
            if video_id:
                return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    except ValueError:
        return None
    return None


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


def compact_description(text: str, max_words: int = MAX_STORY_DESCRIPTION_WORDS) -> str:
    """Collapse whitespace and keep at most ``max_words`` words.

    The digest is a scannable notification, not a reader: fifty words gives the
    owner usable context without opening the article, with one click for the rest.
    """
    words = collapse_whitespace(text).split()
    if not words or max_words <= 0:
        return ""
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]).rstrip(".,;:") + "…"


def _alternate_links(story: DigestStory) -> list[str]:
    parts: list[str] = []
    seen: set[str] = set()
    for url in story.alternate_urls:
        if len(parts) >= MAX_ALTERNATE_LINKS:
            break
        if not is_safe_link(url) or url in seen:
            continue
        seen.add(url)
        parts.append(markdown_link(url, domain_of(url) or "source"))
    return parts


def _story_line(story: DigestStory, style: _StoryStyle, now: datetime) -> str:
    """Render one story as a single compact line inside a category block."""
    raw_title = truncate(collapse_whitespace(story.title), style.title_chars)
    if is_safe_link(story.url):
        label = markdown_link(story.url, raw_title)
    else:
        label = escape_markdown(raw_title)

    parts = [f"• {label}"]
    description = compact_description(story.description or "", style.description_words)
    if story.is_preprint:
        description = f"preprint. {description}" if description else "preprint"
    if description:
        parts.append(f" — {escape_markdown(description)}")

    meta: list[str] = []
    if style.include_source:
        source = truncate(collapse_whitespace(story.source_name), MAX_STORY_SOURCE_CHARS)
        if source:
            meta.append(escape_markdown(source))
    if style.include_age:
        meta.append(escape_markdown(humanize_age(now - story.published_at)))
    if style.include_alternates:
        alternates = _alternate_links(story)
        if alternates:
            meta.append("also " + ", ".join(alternates))
    if meta:
        parts.append(" · " + " · ".join(meta))
    return "".join(parts)


def _story_card_description(story: DigestStory, style: _StoryStyle, now: datetime) -> str:
    """Render the description-only text of a story card."""
    description = compact_description(story.description or "", style.description_words)
    if story.is_preprint:
        description = f"preprint. {description}" if description else "preprint"
    parts: list[str] = []
    if description:
        parts.append(escape_markdown(description))
    meta: list[str] = []
    if style.include_source:
        source = truncate(collapse_whitespace(story.source_name), MAX_STORY_SOURCE_CHARS)
        if source:
            meta.append(escape_markdown(source))
    if style.include_age:
        meta.append(escape_markdown(humanize_age(now - story.published_at)))
    if style.include_alternates:
        alternates = _alternate_links(story)
        if alternates:
            meta.append("also " + ", ".join(alternates))
    if meta:
        parts.append(" · ".join(meta))
    return " · ".join(parts)


def _story_card(
    category: DigestCategory, story: DigestStory, style: _StoryStyle, now: datetime
) -> dict[str, Any]:
    """Render one story as a single embed card (square) with colour and thumbnail."""
    title = truncate(escape_markdown(collapse_whitespace(story.title)), style.title_chars)
    if story.badge:
        title = truncate(f"{story.badge.upper()} · {title}", style.title_chars)
    card: dict[str, Any] = {
        "title": title,
        "color": _color_value(category.color),
        "timestamp": format_utc(story.published_at),
    }
    if is_safe_link(story.url):
        card["url"] = story.url
    thumbnail = _youtube_thumbnail(story.url) if story.url else None
    if not thumbnail and story.image_url and is_safe_link(story.image_url):
        thumbnail = story.image_url
    if thumbnail and is_safe_link(thumbnail):
        card["thumbnail"] = {"url": thumbnail}
    description = _story_card_description(story, style, now)
    if description:
        card["description"] = truncate(description, MAX_DESCRIPTION_CHARS)
    return card


def _badge_prefix(story: DigestStory) -> str:
    return f"{story.badge.upper()} · " if story.badge else ""


def _category_tag(category: DigestCategory) -> str:
    """Short, stable tag used to label a grid tile."""
    tag = _CATEGORY_TAGS.get(category.id) or category.id.replace("_", " ").upper()
    return truncate(tag, MAX_GRID_TAG_CHARS)


def _grid_field_name(category: DigestCategory, story: DigestStory, style: _StoryStyle) -> str:
    """One tile label: badge, category tag and a clickable, escaped headline."""
    title = truncate(collapse_whitespace(story.title), style.title_chars)
    prefix = f"{_badge_prefix(story)}{escape_markdown(_category_tag(category))} · "
    if is_safe_link(story.url):
        linked = markdown_link(story.url, title)
        if len(prefix) + len(linked) <= MAX_FIELD_NAME_CHARS:
            return prefix + linked
    return truncate(prefix + escape_markdown(title), MAX_FIELD_NAME_CHARS)


def _grid_field_value(story: DigestStory, style: _StoryStyle, now: datetime) -> str:
    """One tile body: description, source, age and absolute timestamp."""
    value = _story_card_description(story, style, now)
    parts = tuple(part for part in (value, format_utc(story.published_at)) if part)
    return truncate(" · ".join(parts), MAX_FIELD_VALUE_CHARS)


def _blank_field() -> dict[str, Any]:
    """Invisible inline field that pads a row without showing visible text."""
    return {"name": BLANK_FIELD_MARKER, "value": BLANK_FIELD_MARKER, "inline": True}


def _grid_embed(fields: list[dict[str, Any]], color: str) -> dict[str, Any]:
    """An embed whose inline fields render as two story tiles per row on desktop."""
    return {"color": _color_value(color), "fields": fields}


def _chunk_fields(fields: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split fields on whole rows, staying below Discord's 25-fields-per-embed limit."""
    return [
        fields[index : index + GRID_FIELDS_PER_EMBED]
        for index in range(0, len(fields), GRID_FIELDS_PER_EMBED)
    ]


def _category_thumbnail(stories: list[DigestStory]) -> str | None:
    """The lead story's safe image, if the category has one."""
    for story in sorted(
        stories, key=lambda item: (item.rank, -item.published_at.timestamp(), item.title)
    ):
        if story.image_url and is_safe_link(story.image_url):
            return story.image_url
    return None


def _category_tile_embed(
    category: DigestCategory,
    stories: list[DigestStory],
    style: _StoryStyle,
    now: datetime,
    *,
    include_images: bool,
) -> dict[str, Any]:
    """One embed for one category: two clickable tiles per desktop row."""
    fields: list[dict[str, Any]] = []
    row_position = 0
    for story in stories:
        fields.append(
            {
                "name": _grid_field_name(category, story, style),
                "value": _grid_field_value(story, style, now),
                "inline": True,
            }
        )
        row_position = (row_position + 1) % INLINE_FIELDS_PER_ROW
        if row_position == GRID_COLUMNS:
            fields.append(_blank_field())
            row_position = (row_position + 1) % INLINE_FIELDS_PER_ROW
    embed: dict[str, Any] = {
        "title": truncate(escape_markdown(category.name), MAX_TITLE_CHARS),
        "color": _color_value(category.color),
        "fields": fields,
    }
    thumbnail = _category_thumbnail(stories) if include_images else None
    if thumbnail:
        embed["thumbnail"] = {"url": thumbnail}
    return embed


def _try_category_tile_build(
    edition: DigestEdition,
    categories: tuple[DigestCategory, ...],
    *,
    style: _StoryStyle,
    footer_prefix: str,
    now: datetime,
    include_images: bool = False,
) -> _BuiltDigest | None:
    """Preferred layout: one coloured embed per category, then the video strip."""
    content = _header_content(edition, footer_prefix)
    ordered = sorted(categories, key=lambda item: item.order)
    videos = _video_pairs(ordered)
    video_ids = {id(story) for _, story in videos}

    embeds: list[dict[str, Any]] = []
    total_text = 0
    for category in ordered:
        tiles = [
            story
            for story in sorted(
                category.stories, key=lambda item: (-item.published_at.timestamp(), item.title)
            )
            if id(story) not in video_ids
        ]
        if not tiles:
            continue
        embed = _category_tile_embed(category, tiles, style, now, include_images=include_images)
        updated = _add_embed(len(embeds), total_text, embed)
        if updated is None:
            return None
        embeds.append(embed)
        total_text = updated

    for category, story in videos:
        card = _story_card(category, story, style, now)
        updated = _add_embed(len(embeds), total_text, card)
        if updated is None:
            return None
        embeds.append(card)
        total_text = updated

    return _BuiltDigest(content=content, embeds=tuple(embeds))


def _video_pairs(
    categories: Iterable[DigestCategory],
) -> tuple[tuple[DigestCategory, DigestStory], ...]:
    """Stories that need a thumbnail card instead of a grid tile."""
    pairs: list[tuple[DigestCategory, DigestStory]] = []
    for category in categories:
        for story in sorted(
            category.stories, key=lambda item: (-item.published_at.timestamp(), item.title)
        ):
            if _youtube_thumbnail(story.url):
                pairs.append((category, story))
    return tuple(pairs)


def _try_grid_build(
    edition: DigestEdition,
    categories: tuple[DigestCategory, ...],
    *,
    style: _StoryStyle,
    footer_prefix: str,
    now: datetime,
) -> _BuiltDigest | None:
    """Preferred layout: inline story tiles plus a thumbnail strip for videos."""
    content = _header_content(edition, footer_prefix)
    ordered = sorted(categories, key=lambda item: item.order)
    videos = _video_pairs(ordered)
    video_ids = {id(story) for _, story in videos}

    fields: list[dict[str, Any]] = []
    row_position = 0
    for category in ordered:
        tiles = [
            story
            for story in sorted(
                category.stories, key=lambda item: (-item.published_at.timestamp(), item.title)
            )
            if id(story) not in video_ids
        ]
        if not tiles:
            continue
        # A new theme always starts on its own row; fill the tail of the
        # previous row with invisible fields so no category shares a line.
        while row_position:
            fields.append(_blank_field())
            row_position = (row_position + 1) % INLINE_FIELDS_PER_ROW
        for story in tiles:
            fields.append(
                {
                    "name": _grid_field_name(category, story, style),
                    "value": _grid_field_value(story, style, now),
                    "inline": True,
                }
            )
            row_position = (row_position + 1) % INLINE_FIELDS_PER_ROW
            if row_position == GRID_COLUMNS:
                # Discord gives inline fields three slots per row; the third
                # slot is blank so exactly two stories show side by side.
                fields.append(_blank_field())
                row_position = (row_position + 1) % INLINE_FIELDS_PER_ROW

    embeds: list[dict[str, Any]] = []
    total_text = 0
    for chunk in _chunk_fields(fields):
        embed = _grid_embed(chunk, ordered[0].color if ordered else "#5865F2")
        updated = _add_embed(len(embeds), total_text, embed)
        if updated is None:
            return None
        embeds.append(embed)
        total_text = updated

    for category, story in videos:
        card = _story_card(category, story, style, now)
        updated = _add_embed(len(embeds), total_text, card)
        if updated is None:
            return None
        embeds.append(card)
        total_text = updated

    return _BuiltDigest(content=content, embeds=tuple(embeds))


def _header_content(edition: DigestEdition, footer_prefix: str) -> str:
    """The digest header: short, like a headline."""
    return truncate(f"# News — {edition.edition_date}", MAX_CONTENT_CHARS)


def _message(
    index: int,
    *,
    kind: MessageKind,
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


def _append_block(text: str, block: str, limit: int, *, blank_line: bool = False) -> str | None:
    separator = "\n\n" if blank_line and text else "\n" if text else ""
    candidate = f"{text}{separator}{block}"
    if len(candidate) > limit:
        return None
    return candidate


def _category_embed(category: DigestCategory, title: str, lines: list[str]) -> dict[str, Any]:
    return {
        "title": truncate(title, MAX_TITLE_CHARS),
        "color": _color_value(category.color),
        "description": truncate("\n".join(lines), MAX_DESCRIPTION_CHARS),
    }


def _add_embed(embed_count: int, total_text: int, embed: dict[str, Any]) -> int | None:
    if embed_count >= MAX_EMBEDS_PER_MESSAGE:
        return None
    size = _embed_text_length(embed)
    if total_text + size > MAX_EMBED_TEXT_CHARS:
        return None
    return total_text + size


def _part_title(title: str, part: int) -> str:
    return title if part <= 1 else f"{title} ({part})"


def _chunk_lines(category: DigestCategory, lines: list[str]) -> list[tuple[str, list[str]]]:
    """Split one category's lines into embed descriptions under the hard limit."""
    base_title = escape_markdown(category.name)
    chunks: list[tuple[str, list[str]]] = []
    chunk: list[str] = []
    for line in lines:
        candidate = "\n".join([*chunk, line])
        if chunk and len(candidate) > MAX_DESCRIPTION_CHARS:
            chunks.append((_part_title(base_title, len(chunks) + 1), chunk))
            chunk = [line]
        else:
            chunk.append(line)
    if chunk:
        chunks.append((_part_title(base_title, len(chunks) + 1), chunk))
    return chunks


def _source_note(edition: DigestEdition) -> str:
    """Very small source-health note rendered at the end of the notification."""
    return f"DI · {edition.source_healthy_count} healthy · {edition.source_failed_count} failed"


def _try_category_build(
    edition: DigestEdition,
    categories: tuple[DigestCategory, ...],
    *,
    style: _StoryStyle,
    footer_prefix: str,
    now: datetime,
) -> _BuiltDigest | None:
    """Final fallback: one embed per non-empty category."""
    content = _header_content(edition, footer_prefix)

    embed_groups: list[list[dict[str, Any]]] = []
    embed_count = 0
    total_text = 0
    overflow: list[tuple[DigestCategory, list[str]]] = []
    embedded_ids: set[str] = set()

    # Fallback layout: one embed per non-empty category. Continuation chunks
    # overflow into the message content, but the category's own section is
    # never sacrificed while other categories get embeds. If even the first
    # chunk cannot fit, try a shorter style instead of degrading the layout.
    ordered = sorted(categories, key=lambda item: item.order)
    for category in reversed(ordered):
        if not category.stories:
            continue
        lines = [_story_line(story, style, now) for story in category.stories]
        if not lines:
            continue
        group: list[dict[str, Any]] = []
        chunks = _chunk_lines(category, lines)
        for index, (title, chunk) in enumerate(chunks):
            embed = _category_embed(category, title, chunk)
            updated = _add_embed(embed_count, total_text, embed)
            if updated is None:
                if index == 0:
                    return None
                overflow.append((category, chunk))
                continue
            embed_count += 1
            total_text = updated
            group.append(embed)
            embedded_ids.add(category.id)
        if not group:
            return None
        embed_groups.append(group)

    embeds = [embed for group in reversed(embed_groups) for embed in group]
    overflow.reverse()

    seen_overflow: set[str] = set()
    for category, lines in overflow:
        if category.id in embedded_ids or category.id in seen_overflow:
            header = f"**{escape_markdown(category.name)} (cont.)**"
        else:
            header = f"**{escape_markdown(category.name)}**"
            seen_overflow.add(category.id)
        probe = _append_block(content, header, MAX_CONTENT_CHARS, blank_line=True)
        if probe is None:
            return None
        content = probe
        for line in lines:
            candidate = _append_block(content, line, MAX_CONTENT_CHARS)
            if candidate is None:
                return None
            content = candidate

    return _BuiltDigest(content=content, embeds=tuple(embeds))


def build_digest_messages(
    edition: DigestEdition,
    categories: tuple[DigestCategory, ...],
    *,
    footer_prefix: str,
    username: str,
    now: datetime,
    include_images: bool = False,
) -> tuple[DiscordMessage, ...]:
    """Build the whole edition as exactly one Discord message.

    One coloured embed per category is preferred: each holds two story tiles per
    desktop row, with blank fields padding Discord's third inline slot. YouTube
    stories use a small thumbnail strip instead of tiles. If the edition exceeds
    the embed or text budget, a shared two-column grid and then one embed per
    category with description lines are tried as fallbacks. The source-health
    note is attached to the last embed footer.
    """

    def finish(built: _BuiltDigest) -> tuple[DiscordMessage, ...]:
        embeds = list(built.embeds)
        if embeds:
            embeds[-1]["footer"] = {"text": _source_note(edition)}
        else:
            content = _append_block(
                built.content, _source_note(edition), MAX_CONTENT_CHARS, blank_line=True
            )
            built = _BuiltDigest(content=content or built.content, embeds=())
        return (
            _message(
                0,
                kind="digest",
                category_id=None,
                content=built.content,
                embeds=embeds,
                username=username,
            ),
        )

    # One embed per category keeps each theme visually separate. If that
    # exceeds Discord's embed or text budget, a shared grid is tried next;
    # description-line embeds remain the final fallback.
    for style in _STORY_STYLES:
        built = _try_category_tile_build(
            edition,
            categories,
            style=style,
            footer_prefix=footer_prefix,
            now=now,
            include_images=include_images,
        )
        if built is not None:
            return finish(built)

    for style in _STORY_STYLES:
        built = _try_grid_build(
            edition,
            categories,
            style=style,
            footer_prefix=footer_prefix,
            now=now,
        )
        if built is not None:
            return finish(built)

    for style in _STORY_STYLES:
        built = _try_category_build(
            edition,
            categories,
            style=style,
            footer_prefix=footer_prefix,
            now=now,
        )
        if built is not None:
            return finish(built)

    # Defensive fallback: an edition with pathological URLs still produces one
    # valid message instead of failing publication.
    content = _append_block(
        _header_content(edition, footer_prefix),
        "⚠️ Edition too large for a single Discord message; open the frozen edition for details.",
        MAX_CONTENT_CHARS,
        blank_line=True,
    ) or _header_content(edition, footer_prefix)
    return (
        _message(
            0,
            kind="digest",
            category_id=None,
            content=content,
            embeds=[],
            username=username,
        ),
    )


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

    def delete(self, message_id: str) -> DeleteResult:
        """Delete one message previously created by this webhook.

        Discord lets a webhook delete its own messages with
        ``DELETE /webhooks/<id>/<token>/messages/<message_id>``. A 404 means the
        message is already gone, which satisfies cleanup and avoids retrying it
        forever, so it is reported as ``confirmed``.
        """
        if not message_id or any(char in message_id for char in "/?#"):
            return DeleteResult("failed", error_message="invalid Discord message id")
        url = f"{self._url.rstrip('/')}/messages/{quote(message_id, safe='')}"
        try:
            response = self._client.delete(url)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return DeleteResult(
                "retryable", error_message="connection failed before the request was sent"
            )
        except httpx.HTTPError:
            return DeleteResult(
                "ambiguous", error_message="deletion state unknown after transmission"
            )

        status = response.status_code
        if 200 <= status < 300 or status == 404:
            return DeleteResult("confirmed", status_code=status)
        if status == 429:
            return DeleteResult("retryable", status_code=status, error_message="Discord rate limit")
        if status in {500, 502, 503, 504}:
            return DeleteResult(
                "ambiguous",
                status_code=status,
                error_message=f"uncertain server response {status}",
            )
        if 500 <= status < 600:
            return DeleteResult(
                "retryable", status_code=status, error_message=f"server response {status}"
            )
        return DeleteResult(
            "failed",
            status_code=status,
            error_message=f"Discord rejected the deletion with status {status}",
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
    "compact_description",
    "escape_markdown",
    "markdown_link",
    "payload_hash",
    "test_payload",
    "truncate",
]
