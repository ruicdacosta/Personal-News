"""Discord payload construction: one message, compact lines, limits, escaping."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from daily_intelligence.publishers.discord import (
    MAX_CONTENT_CHARS,
    MAX_DESCRIPTION_CHARS,
    MAX_EMBED_TEXT_CHARS,
    MAX_EMBEDS_PER_MESSAGE,
    MAX_STORY_TITLE_CHARS,
    DigestCategory,
    DigestEdition,
    DigestStory,
    build_digest_messages,
    compact_description,
    escape_markdown,
    markdown_link,
    payload_hash,
    truncate,
)

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)
EDITION = DigestEdition(
    id="2026-11-25-abcdef12",
    edition_date="2026-11-25",
    story_count=2,
    category_count=1,
    source_healthy_count=40,
    source_failed_count=1,
    degraded=True,
)


def _story(index: int, **overrides: object) -> DigestStory:
    values: dict[str, object] = {
        "title": f"Story number {index}",
        "url": f"https://example.com/story-{index}",
        "source_name": "Example Source",
        "published_at": NOW - timedelta(hours=index + 1),
        "description": "A short description of the story.",
        "language": "en",
        "is_preprint": False,
        "alternate_urls": (),
    }
    values.update(overrides)
    return DigestStory(**values)  # type: ignore[arg-type]


def _category(count: int, **overrides: object) -> DigestCategory:
    values: dict[str, object] = {
        "id": "international",
        "name": "International News",
        "color": "#3498DB",
        "order": 0,
        "stories": tuple(_story(index) for index in range(count)),
    }
    values.update(overrides)
    return DigestCategory(**values)  # type: ignore[arg-type]


def _messages(
    categories: tuple[DigestCategory, ...], edition: DigestEdition = EDITION
) -> tuple[object, ...]:
    return build_digest_messages(
        edition,
        categories,
        footer_prefix="DI",
        username="Daily Intelligence",
        now=NOW,
    )


def _embed_text(embed: dict[str, object]) -> int:
    return len(str(embed.get("title", ""))) + len(str(embed.get("description", "")))


def test_compact_description_keeps_first_ten_words() -> None:
    text = "one two three four five six seven eight nine ten eleven twelve"
    assert compact_description(text) == "one two three four five six seven eight nine ten…"
    assert compact_description("short text") == "short text"
    assert compact_description("   ") == ""
    assert compact_description("one two three", 2) == "one two…"
    assert compact_description("one two three", 0) == ""


def test_escaping_handles_discord_markdown() -> None:
    assert escape_markdown("*bold* _italic_ [link](x)") == (
        "\\*bold\\* \\_italic\\_ \\[link\\]\\(x\\)"
    )
    assert truncate("abcdef", 4) == "abc…"
    assert truncate("abc", 4) == "abc"
    assert truncate("abc", 0) == ""


def test_markdown_link_rejects_unsafe_urls() -> None:
    assert markdown_link("javascript:alert(1)", "click") == "click"
    assert markdown_link("https://example.com/a(b)", "source") == (
        "[source](https://example.com/a%28b%29)"
    )


def test_edition_is_exactly_one_message_with_header_and_category_embed() -> None:
    messages = _messages((_category(2),))
    assert len(messages) == 1
    message = messages[0]
    assert message.kind == "digest"
    assert message.message_index == 0
    assert message.category_id is None

    content = message.payload["content"]
    assert "2026-11-25" in content
    assert "2026-11-25-abcdef12" in content
    assert "40 healthy" in content
    assert "1 failed" in content
    assert "Degraded" in content
    assert len(content) <= MAX_CONTENT_CHARS

    assert message.payload["allowed_mentions"] == {"parse": []}
    assert message.payload_hash == payload_hash(message.payload)

    embeds = message.payload["embeds"]
    assert len(embeds) == 1
    embed = embeds[0]
    assert embed["title"] == "International News"
    assert embed["color"] == 0x3498DB
    assert "Story number 0" in embed["description"]
    assert "Story number 1" in embed["description"]
    assert "A short description of the story." in embed["description"]
    assert "Example Source" in embed["description"]


def test_story_lines_use_the_first_ten_description_words() -> None:
    description = "one two three four five six seven eight nine ten eleven twelve"
    messages = _messages((_category(0, stories=(_story(0, description=description),)),))
    text = messages[0].payload["embeds"][0]["description"]
    assert "one two three four five six seven eight nine ten…" in text
    assert "eleven" not in text


def test_all_categories_share_the_single_message() -> None:
    categories = (
        _category(1, id="international", name="International News", order=0),
        _category(1, id="energy", name="Energy and Sustainability", order=1, color="#2ECC71"),
    )
    messages = _messages(categories)
    assert len(messages) == 1
    embeds = messages[0].payload["embeds"]
    assert [embed["title"] for embed in embeds] == [
        "International News",
        "Energy and Sustainability",
    ]
    assert messages[0].payload["content"].count("Edition") == 1


def test_empty_edition_has_one_message_without_embeds() -> None:
    messages = _messages(())
    assert len(messages) == 1
    assert messages[0].kind == "digest"
    assert "embeds" not in messages[0].payload


def test_unsafe_story_url_is_plain_text() -> None:
    messages = _messages((_category(0, stories=(_story(0, url="javascript:alert(1)"),)),))
    text = messages[0].payload["embeds"][0]["description"]
    assert "Story number 0" in text
    assert "javascript" not in json.dumps(messages[0].payload)


def test_long_title_is_truncated() -> None:
    messages = _messages((_category(0, stories=(_story(0, title="t" * 400),)),))
    text = messages[0].payload["embeds"][0]["description"]
    assert "t" * (MAX_STORY_TITLE_CHARS - 1) + "…" in text
    assert "t" * MAX_STORY_TITLE_CHARS not in text


def test_alternate_links_appear_when_space_allows() -> None:
    story = _story(
        0,
        alternate_urls=(
            "https://other.example/report",
            "javascript:alert(1)",
            "https://other.example/report",
        ),
    )
    messages = _messages((_category(0, stories=(story,)),))
    text = messages[0].payload["embeds"][0]["description"]
    assert "also [other.example](https://other.example/report)" in text
    assert "javascript" not in json.dumps(messages[0].payload)


def test_preprint_and_language_are_handled_without_fields() -> None:
    story = _story(0, description="Plain description", language="pt", is_preprint=True)
    messages = _messages((_category(0, stories=(story,)),))
    text = messages[0].payload["embeds"][0]["description"]
    assert "preprint. Plain description" in text
    assert "language" not in text.lower()


def test_large_edition_stays_one_message_and_respects_limits() -> None:
    categories = tuple(
        _category(
            4,
            id=f"category-{index}",
            name=f"Category {index}",
            order=index,
            color="#3498DB",
            stories=tuple(
                _story(
                    index * 4 + offset,
                    title=f"Story {index}-{offset} " + "x" * 80,
                    url=f"https://example.com/category-{index}/story-{offset}",
                    description="word " * 200,
                    alternate_urls=(f"https://mirror.example/{index}/{offset}",),
                )
                for offset in range(4)
            ),
        )
        for index in range(8)
    )
    messages = _messages(categories)

    assert len(messages) == 1
    message = messages[0]
    assert len(message.payload["content"]) <= MAX_CONTENT_CHARS
    embeds = message.payload.get("embeds", [])
    assert len(embeds) <= MAX_EMBEDS_PER_MESSAGE
    assert sum(_embed_text(embed) for embed in embeds) <= MAX_EMBED_TEXT_CHARS
    for embed in embeds:
        assert len(str(embed.get("description", ""))) <= MAX_DESCRIPTION_CHARS

    rendered = message.payload["content"] + "\n".join(
        str(embed.get("description", "")) for embed in embeds
    )
    assert rendered.count("•") == 32


def test_payload_hash_is_stable_and_sensitive() -> None:
    first = _messages((_category(2),))
    second = _messages((_category(2),))
    assert [message.payload_hash for message in first] == [
        message.payload_hash for message in second
    ]
    changed = _messages((_category(0, stories=(_story(0, title="Different"),)),))
    assert changed[0].payload_hash != first[0].payload_hash
