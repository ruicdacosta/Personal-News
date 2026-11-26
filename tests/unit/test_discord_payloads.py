"""Discord payload construction: limits, escaping and determinism."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from daily_intelligence.publishers.discord import (
    MAX_CONTENT_CHARS,
    MAX_DESCRIPTION_CHARS,
    MAX_EMBED_TEXT_CHARS,
    MAX_EMBEDS_PER_MESSAGE,
    MAX_TITLE_CHARS,
    DigestCategory,
    DigestEdition,
    DigestStory,
    build_digest_messages,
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


def _messages(category: DigestCategory, edition: DigestEdition = EDITION):
    return build_digest_messages(
        edition,
        (category,),
        footer_prefix="DI",
        username="Daily Intelligence",
        now=NOW,
    )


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


def test_header_contains_counts_and_disables_mentions() -> None:
    messages = _messages(_category(0), edition=EDITION)
    header = messages[0]
    assert header.kind == "header"
    assert header.message_index == 0
    content = header.payload["content"]
    assert "2026-11-25" in content
    assert "2026-11-25-abcdef12" in content
    assert "40 healthy" in content
    assert "1 failed" in content
    assert "Degraded" in content
    assert header.payload["allowed_mentions"] == {"parse": []}
    assert len(content) <= MAX_CONTENT_CHARS
    assert header.payload_hash == payload_hash(header.payload)


def test_one_message_per_category_when_it_fits() -> None:
    messages = _messages(_category(2))
    assert [message.kind for message in messages] == ["header", "category"]
    category = messages[1]
    assert category.category_id == "international"
    assert len(category.payload["embeds"]) == 2
    assert category.payload["content"] == "International News"


def test_category_splits_at_ten_embeds() -> None:
    messages = _messages(_category(12))
    categories = [message for message in messages if message.kind == "category"]
    assert len(categories) == 2
    assert [len(message.payload["embeds"]) for message in categories] == [10, 2]
    assert [message.message_index for message in messages] == [0, 1, 2]


def test_embed_text_budget_is_respected() -> None:
    stories = tuple(
        _story(index, description="word " * 1200, title=f"Story {index} " + "x" * 200)
        for index in range(8)
    )
    messages = _messages(_category(0, stories=stories))
    assert len(messages) > 2
    for message in messages[1:]:
        total = 0
        for embed in message.payload["embeds"]:
            total += len(embed.get("title", "")) + len(embed.get("description", ""))
            total += sum(
                len(field["name"]) + len(field["value"]) for field in embed.get("fields", [])
            )
            total += len(embed.get("footer", {}).get("text", ""))
        assert total <= MAX_EMBED_TEXT_CHARS
        assert len(message.payload["embeds"]) <= MAX_EMBEDS_PER_MESSAGE
        assert len(message.payload["content"]) <= MAX_CONTENT_CHARS


def test_story_embed_carries_attribution_and_alternates() -> None:
    story = _story(
        1,
        title="A *headline* with markdown",
        description="Plain description",
        language="pt",
        is_preprint=True,
        alternate_urls=(
            "https://other.example/report",
            "javascript:alert(1)",
            "https://other.example/report",
        ),
    )
    messages = _messages(_category(0, stories=(story,)))
    embed = messages[1].payload["embeds"][0]
    assert embed["title"] == "A \\*headline\\* with markdown"
    assert embed["url"] == "https://example.com/story-1"
    assert embed["color"] == 0x3498DB
    assert embed["timestamp"] == "2026-11-25T05:00:00Z"
    fields = {field["name"]: field["value"] for field in embed["fields"]}
    assert fields["Source"] == "Example Source"
    assert fields["Age"] == "2 h"
    assert fields["Language"] == "pt"
    assert "Preprint." in embed["description"]
    assert "[other.example](https://other.example/report)" in embed["description"]
    assert "javascript" not in json.dumps(embed)


def test_unsafe_story_url_is_omitted() -> None:
    messages = _messages(_category(0, stories=(_story(0, url="javascript:alert(1)"),)))
    embed = messages[1].payload["embeds"][0]
    assert "url" not in embed


def test_long_title_and_description_are_truncated() -> None:
    story = _story(0, title="t" * 400, description="d" * 5000)
    messages = _messages(_category(0, stories=(story,)))
    embed = messages[1].payload["embeds"][0]
    assert len(embed["title"]) <= MAX_TITLE_CHARS
    assert len(embed["description"]) <= MAX_DESCRIPTION_CHARS


def test_payload_hash_is_stable_and_sensitive() -> None:
    first = _messages(_category(2))
    second = _messages(_category(2))
    assert [message.payload_hash for message in first] == [
        message.payload_hash for message in second
    ]
    changed = _messages(_category(0, stories=(_story(0, title="Different"),)))
    assert changed[1].payload_hash != first[1].payload_hash
