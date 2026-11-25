"""Normalisation of parsed entries into storable articles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from daily_intelligence.collectors.feed import ParsedEntry
from daily_intelligence.configuration import SourceConfig
from daily_intelligence.processing.articles import (
    article_fingerprint,
    normalize_entries,
    normalize_entry,
    normalize_language,
)

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def _source(**overrides: object) -> SourceConfig:
    values: dict[str, object] = {
        "id": "test_source",
        "name": "Test Source",
        "url": "https://example.com/feed.xml",
        "categories": ("ai",),
        "language": "en",
        "type": "journalism",
        "weight": 0.7,
    }
    values.update(overrides)
    return SourceConfig.model_validate(values)


def _entry(**overrides: object) -> ParsedEntry:
    values: dict[str, object] = {
        "title": "A story",
        "link": "https://example.com/story?utm_source=rss&id=1",
        "guid": "guid-1",
        "guid_hash": "a" * 32,
        "summary_html": "<p>Summary text</p>",
        "published_at": NOW - timedelta(hours=2),
        "updated_at": None,
    }
    values.update(overrides)
    return ParsedEntry(**values)  # type: ignore[arg-type]


def test_normalizes_a_typical_entry() -> None:
    article = normalize_entry(_entry(), _source(), now=NOW, future_tolerance_hours=2)
    assert article is not None
    assert article.title == "A story"
    assert article.canonical_url == "https://example.com/story?id=1"
    assert article.original_url == "https://example.com/story?utm_source=rss&id=1"
    assert article.description_text == "Summary text"
    assert article.language == "en"
    assert article.published_at_source == "feed"
    assert article.published_at == NOW - timedelta(hours=2)
    assert len(article.article_id) == 32
    assert len(article.canonical_url_hash) == 64


def test_strips_html_from_title_and_description() -> None:
    article = normalize_entry(
        _entry(title="<b>Bold</b> title", summary_html="<p>Hello <em>world</em></p>"),
        _source(),
        now=NOW,
        future_tolerance_hours=2,
    )
    assert article is not None
    assert article.title == "Bold title"
    assert article.description_text == "Hello world"


def test_uses_a_url_guid_when_the_link_is_missing() -> None:
    article = normalize_entry(
        _entry(link=None, guid="https://example.com/from-guid"),
        _source(),
        now=NOW,
        future_tolerance_hours=2,
    )
    assert article is not None
    assert article.canonical_url == "https://example.com/from-guid"


def test_rejects_an_entry_without_a_usable_url() -> None:
    assert (
        normalize_entry(
            _entry(link=None, guid="opaque-guid"),
            _source(),
            now=NOW,
            future_tolerance_hours=2,
        )
        is None
    )


def test_missing_publication_time_uses_first_seen() -> None:
    article = normalize_entry(
        _entry(published_at=None, updated_at=None),
        _source(),
        now=NOW,
        future_tolerance_hours=2,
    )
    assert article is not None
    assert article.published_at == NOW
    assert article.published_at_source == "first_seen"


def test_updated_time_is_used_when_publication_is_missing() -> None:
    article = normalize_entry(
        _entry(published_at=None, updated_at=NOW - timedelta(minutes=15)),
        _source(),
        now=NOW,
        future_tolerance_hours=2,
    )
    assert article is not None
    assert article.published_at_source == "updated"
    assert article.published_at == NOW - timedelta(minutes=15)


def test_future_timestamp_is_replaced_and_flagged() -> None:
    article = normalize_entry(
        _entry(published_at=NOW + timedelta(days=30)),
        _source(),
        now=NOW,
        future_tolerance_hours=2,
    )
    assert article is not None
    assert article.published_at == NOW
    assert article.published_at_source == "future_rejected"


def test_language_falls_back_to_the_source() -> None:
    article = normalize_entry(
        _entry(language=None),
        _source(language="pt"),
        now=NOW,
        future_tolerance_hours=2,
    )
    assert article is not None
    assert article.language == "pt"


def test_normalize_language() -> None:
    assert normalize_language("en") == "en"
    assert normalize_language("pt_BR") == "pt-BR"
    assert normalize_language("PT-pt") == "pt-PT"
    assert normalize_language("english") is None
    assert normalize_language("") is None
    assert normalize_language(None) is None


def test_duplicate_urls_in_one_feed_are_collapsed() -> None:
    entries = (
        _entry(link="https://example.com/a?utm_source=one"),
        _entry(link="https://example.com/a?utm_source=two", guid="guid-2"),
        _entry(link="https://example.com/b", guid="guid-3"),
    )
    articles = normalize_entries(entries, _source(), now=NOW, future_tolerance_hours=2)
    assert len(articles) == 2
    assert {article.canonical_url for article in articles} == {
        "https://example.com/a",
        "https://example.com/b",
    }


def test_fingerprint_is_stable() -> None:
    article = normalize_entry(_entry(), _source(), now=NOW, future_tolerance_hours=2)
    assert article is not None
    assert article_fingerprint(article) == article_fingerprint(article)
    assert len(article_fingerprint(article)) == 32
