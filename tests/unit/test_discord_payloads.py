"""Discord payload construction: one message, grid tiles, compact lines, limits."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from daily_intelligence.publishers.discord import (
    _STORY_STYLES,
    BLANK_FIELD_MARKER,
    GRID_COLUMNS,
    INLINE_FIELDS_PER_ROW,
    MAX_CONTENT_CHARS,
    MAX_EMBED_TEXT_CHARS,
    MAX_FIELD_NAME_CHARS,
    MAX_FIELD_VALUE_CHARS,
    MAX_STORY_TITLE_CHARS,
    DigestCategory,
    DigestEdition,
    DigestStory,
    _embed_text_length,
    _try_category_build,
    _try_grid_build,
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
    categories: tuple[DigestCategory, ...],
    edition: DigestEdition = EDITION,
    *,
    include_images: bool = False,
) -> tuple[object, ...]:
    return build_digest_messages(
        edition,
        categories,
        footer_prefix="DI",
        username="Daily Intelligence",
        now=NOW,
        include_images=include_images,
    )


def _embed_text(embed: dict[str, object]) -> int:
    return _embed_text_length(embed)  # type: ignore[arg-type]


def _tiles(fields: list[dict[str, object]]) -> list[dict[str, object]]:
    """Story fields only; blank spacer fields are layout, not content."""
    return [field for field in fields if field["name"] != BLANK_FIELD_MARKER]


def test_compact_description_keeps_first_fifty_words() -> None:
    words = [f"word{index}" for index in range(60)]
    text = " ".join(words)
    assert compact_description(text) == " ".join(words[:50]) + "…"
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


def test_edition_is_exactly_one_message_with_grid_tiles() -> None:
    messages = _messages((_category(2),))
    assert len(messages) == 1
    message = messages[0]
    assert message.kind == "digest"
    assert message.message_index == 0
    assert message.category_id is None

    content = message.payload["content"]
    assert content == "# News — 2026-11-25"
    assert len(content) <= MAX_CONTENT_CHARS

    embeds = message.payload["embeds"]
    assert len(embeds) == 1
    assert embeds[0]["title"] == "International News"
    assert embeds[0]["color"] == 0x3498DB
    fields = embeds[0]["fields"]
    assert len(fields) == 3  # two tiles plus the blank third slot of the row
    assert all(field["inline"] is True for field in fields)
    assert fields[0]["name"] == "INTL · [Story number 0](https://example.com/story-0)"
    assert fields[1]["name"] == "INTL · [Story number 1](https://example.com/story-1)"
    assert fields[2]["name"] == BLANK_FIELD_MARKER
    assert fields[2]["value"] == BLANK_FIELD_MARKER
    assert fields[0]["value"] == (
        "A short description of the story. · Example Source · 1 h · 2026-11-25T06:00:00Z"
    )
    assert fields[1]["value"] == (
        "A short description of the story. · Example Source · 2 h · 2026-11-25T05:00:00Z"
    )
    assert embeds[-1]["footer"] == {"text": "DI · 40 healthy · 1 failed"}

    assert message.payload["allowed_mentions"] == {"parse": []}
    assert message.payload_hash == payload_hash(message.payload)


def test_grid_tiles_render_as_two_columns_with_blank_padding() -> None:
    messages = _messages((_category(6),))
    fields = messages[0].payload["embeds"][0]["fields"]
    assert GRID_COLUMNS == 2
    assert INLINE_FIELDS_PER_ROW == 3
    assert len(fields) == 9  # three rows of two tiles plus one blank each
    assert all(field["inline"] is True for field in fields)
    assert [field["name"] for field in _tiles(fields)] == [
        f"INTL · [Story number {index}](https://example.com/story-{index})" for index in range(6)
    ]
    assert [index for index, field in enumerate(fields) if field["name"] == BLANK_FIELD_MARKER] == [
        2,
        5,
        8,
    ]


def test_each_category_gets_its_own_embed_and_row() -> None:
    categories = (
        _category(3, id="international", name="International News", order=0),
        _category(2, id="energy", name="Energy and Sustainability", order=1, color="#2ECC71"),
    )
    embeds = _messages(categories)[0].payload["embeds"]

    assert len(embeds) == 2
    assert [embed["title"] for embed in embeds] == [
        "International News",
        "Energy and Sustainability",
    ]
    assert [embed["color"] for embed in embeds] == [0x3498DB, 0x2ECC71]

    for embed in embeds:
        fields = embed["fields"]
        assert all(field["inline"] is True for field in fields)
        assert [
            index for index, field in enumerate(fields) if field["name"] == BLANK_FIELD_MARKER
        ] == [2]
        assert str(fields[0]["name"]).startswith("INTL · " if embed is embeds[0] else "ENERGY · ")


def test_single_message_keeps_categories_in_order() -> None:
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
    names = [str(field["name"]) for embed in embeds for field in _tiles(embed["fields"])]
    assert [name.split(" · ")[0] for name in names] == ["INTL", "ENERGY"]


def test_empty_edition_has_one_message_with_source_note() -> None:
    messages = _messages(())
    assert len(messages) == 1
    assert messages[0].kind == "digest"
    assert "embeds" not in messages[0].payload
    content = messages[0].payload["content"]
    assert content.startswith("# News — 2026-11-25")
    assert "DI · 40 healthy · 1 failed" in content


def test_unsafe_story_url_is_plain_text() -> None:
    messages = _messages((_category(0, stories=(_story(0, url="javascript:alert(1)"),)),))
    field = messages[0].payload["embeds"][0]["fields"][0]
    assert field["name"] == "INTL · Story number 0"
    assert "javascript" not in json.dumps(messages[0].payload)


def test_long_title_is_truncated() -> None:
    messages = _messages((_category(0, stories=(_story(0, title="t" * 400),)),))
    field = messages[0].payload["embeds"][0]["fields"][0]
    assert "INTL · [" in field["name"]
    assert "t" * (MAX_STORY_TITLE_CHARS - 1) + "…" in field["name"]
    assert len(field["name"]) <= MAX_FIELD_NAME_CHARS


def test_grid_fields_respect_length_limits() -> None:
    story = _story(
        0,
        title="title " * 80,
        description="word " * 400,
        source_name="S" * 100,
    )
    field = _messages((_category(0, stories=(story,)),))[0].payload["embeds"][0]["fields"][0]
    assert len(field["name"]) <= MAX_FIELD_NAME_CHARS
    assert len(field["value"]) <= MAX_FIELD_VALUE_CHARS


def test_alternate_links_are_kept_in_the_tile() -> None:
    story = _story(
        0,
        alternate_urls=(
            "https://other.example/report",
            "javascript:alert(1)",
            "https://other.example/report",
        ),
    )
    messages = _messages((_category(0, stories=(story,)),))
    assert (
        "also [other.example](https://other.example/report)"
        in messages[0].payload["embeds"][0]["fields"][0]["value"]
    )


def test_preprint_marker_is_kept_in_the_tile() -> None:
    story = _story(0, description="Plain description", language="pt", is_preprint=True)
    messages = _messages((_category(0, stories=(story,)),))
    field = messages[0].payload["embeds"][0]["fields"][0]
    assert field["value"].startswith("preprint. Plain description · Example Source · 1 h")


def test_youtube_thumbnail_is_added_to_video_cards() -> None:
    messages = _messages(
        (
            _category(
                0,
                stories=(
                    _story(
                        0,
                        title="Le Dessous des Cartes — ARTE",
                        url="https://www.youtube.com/watch?v=abc123xyz",
                    ),
                    _story(
                        1, title="Razão Automóvel", url="https://www.youtube.com/shorts/Q8Jt5SNZFWQ"
                    ),
                ),
            ),
        )
    )
    cards = messages[0].payload["embeds"]
    assert len(cards) == 2
    assert cards[0]["thumbnail"] == {"url": "https://i.ytimg.com/vi/abc123xyz/hqdefault.jpg"}
    assert cards[1]["thumbnail"] == {"url": "https://i.ytimg.com/vi/Q8Jt5SNZFWQ/hqdefault.jpg"}
    assert all("fields" not in card for card in cards)


def test_category_thumbnail_uses_the_lead_story_with_a_safe_image() -> None:
    stories = (
        _story(0, image_url="https://cdn.example/second.jpg", rank=2),
        _story(1, image_url="https://cdn.example/lead.jpg", rank=1),
    )
    messages = _messages((_category(0, stories=stories),), include_images=True)
    embed = messages[0].payload["embeds"][0]
    assert embed["thumbnail"] == {"url": "https://cdn.example/lead.jpg"}


def test_category_thumbnail_is_omitted_without_images_or_when_disabled() -> None:
    stories = (_story(0, image_url="https://cdn.example/lead.jpg"),)
    without_images = _messages((_category(0, stories=stories),))
    assert "thumbnail" not in without_images[0].payload["embeds"][0]

    no_image_story = (_story(0, image_url=None),)
    enabled = _messages((_category(0, stories=no_image_story),), include_images=True)
    assert "thumbnail" not in enabled[0].payload["embeds"][0]


def test_new_and_update_badges_label_tiles_and_video_cards() -> None:
    category = _category(
        0,
        stories=(
            _story(0, badge="new"),
            _story(1, badge="update"),
        ),
    )
    messages = _messages((category,))
    fields = messages[0].payload["embeds"][0]["fields"]
    assert fields[0]["name"].startswith("NEW · INTL · ")
    assert fields[1]["name"].startswith("UPDATE · INTL · ")

    video = _category(
        0,
        id="video_picks",
        name="Video Picks",
        stories=(_story(0, badge="update", url="https://youtu.be/Q8Jt5SNZFWQ"),),
    )
    card = _messages((video,))[0].payload["embeds"][0]
    assert card["title"].startswith("UPDATE · ")


def test_video_stories_are_not_duplicated_as_grid_tiles() -> None:
    video_category = _category(
        0,
        id="video_picks",
        name="Video Picks",
        order=1,
        stories=(
            _story(0, title="Video number 0", url="https://www.youtube.com/watch?v=abc123xyz"),
            _story(1, title="Video number 1", url="https://youtu.be/Q8Jt5SNZFWQ"),
        ),
    )
    messages = _messages((_category(1), video_category))
    embeds = messages[0].payload["embeds"]

    assert "fields" in embeds[0]
    assert len(_tiles(embeds[0]["fields"])) == 1
    assert len(embeds[0]["fields"]) == 1  # no trailing padding after the last tile
    assert len(embeds) == 3
    assert all("thumbnail" in embed for embed in embeds[1:])
    rendered = json.dumps(messages[0].payload)
    assert rendered.count("Story number 0") == 1
    assert rendered.count("Video number 0") == 1
    assert rendered.count("Video number 1") == 1


def _large_categories() -> tuple[DigestCategory, ...]:
    return tuple(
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


def test_large_edition_gives_each_category_an_embed() -> None:
    messages = _messages(_large_categories())

    assert len(messages) == 1
    message = messages[0]
    assert len(message.payload["content"]) <= MAX_CONTENT_CHARS
    embeds = message.payload.get("embeds", [])
    assert len(embeds) == 8
    assert [embed["title"] for embed in embeds] == [f"Category {index}" for index in range(8)]
    assert sum(_embed_text(embed) for embed in embeds) <= MAX_EMBED_TEXT_CHARS

    fields = [field for embed in embeds for field in embed["fields"]]
    tiles = _tiles(fields)
    assert len(tiles) == 32
    assert [len(embed["fields"]) for embed in embeds] == [6] * 8
    assert all(field["inline"] is True for field in fields)
    assert len(fields[0]["name"]) <= MAX_FIELD_NAME_CHARS
    assert len(fields[0]["value"]) <= MAX_FIELD_VALUE_CHARS
    assert "Story 0-0" in tiles[0]["name"]
    assert "Story 7-3" in tiles[-1]["name"]


def test_shared_grid_fallback_chunks_on_whole_rows() -> None:
    built = _try_grid_build(
        EDITION,
        _large_categories(),
        style=_STORY_STYLES[-1],
        footer_prefix="DI",
        now=NOW,
    )
    assert built is not None
    embeds = list(built.embeds)
    assert [len(embed["fields"]) for embed in embeds] == [24, 24]
    fields = [field for embed in embeds for field in embed["fields"]]
    assert len(_tiles(fields)) == 32
    assert len(fields) == 48  # 32 tiles plus 16 blank spacers


def test_category_fallback_keeps_every_category() -> None:
    categories = tuple(
        _category(
            2,
            id=f"category-{index}",
            name=f"Category {index}",
            order=index,
        )
        for index in range(8)
    )
    built = _try_category_build(
        EDITION,
        categories,
        style=_STORY_STYLES[0],
        footer_prefix="DI",
        now=NOW,
    )
    assert built is not None
    embed_titles = {str(embed.get("title")) for embed in built.embeds}
    assert {f"Category {index}" for index in range(8)} <= embed_titles
    assert sum(_embed_text(embed) for embed in built.embeds) <= MAX_EMBED_TEXT_CHARS


def test_payload_hash_is_stable_and_sensitive() -> None:
    first = _messages((_category(2),))
    second = _messages((_category(2),))
    assert [message.payload_hash for message in first] == [
        message.payload_hash for message in second
    ]
    changed = _messages((_category(0, stories=(_story(0, title="Different"),)),))
    assert changed[0].payload_hash != first[0].payload_hash
