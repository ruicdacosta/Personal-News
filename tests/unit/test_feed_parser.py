"""RSS, Atom and RDF parsing plus unsafe-XML rejection."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from daily_intelligence.collectors.feed import parse_feed
from daily_intelligence.errors import ParseError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_parses_rss_2_0() -> None:
    feed = parse_feed(_read("rss2_basic.xml"))
    assert feed.title == "Example News"
    assert feed.language == "en-gb"
    assert len(feed.entries) == 2

    first = feed.entries[0]
    assert first.title == "First story & more"
    assert first.link == "https://example.com/news/first?utm_source=rss&id=1"
    assert first.guid == "first-guid"
    assert first.guid_hash is not None and len(first.guid_hash) == 32
    assert first.published_at == datetime(2026, 11, 25, 6, 0, tzinfo=UTC)
    assert first.authors == ("Ada Lovelace",)
    assert first.tags == ("Technology",)
    assert "<strong>world</strong>" in (first.summary_html or "")
    # feedparser's own sanitiser already strips active content; our text layer
    # then removes all remaining markup.
    assert "script" not in (first.summary_html or "").lower()

    second = feed.entries[1]
    assert second.published_at is None
    assert second.guid == "second-guid"


def test_parses_atom() -> None:
    feed = parse_feed(_read("atom_basic.xml"))
    assert feed.title == "Atom Example"
    assert len(feed.entries) == 1
    entry = feed.entries[0]
    assert entry.title == "Atom entry"
    assert entry.link == "https://example.org/posts/atom-entry"
    assert entry.guid == "tag:example.org,2026:1"
    assert entry.authors == ("Grace Hopper",)
    assert entry.published_at == datetime(2026, 11, 25, 6, 0, tzinfo=UTC)
    assert entry.updated_at == datetime(2026, 11, 25, 6, 30, tzinfo=UTC)


def test_parses_rss_1_0_rdf() -> None:
    feed = parse_feed(_read("rdf_basic.xml"))
    assert feed.title == "RDF Example"
    assert len(feed.entries) == 1
    entry = feed.entries[0]
    assert entry.title == "RDF item"
    assert entry.link == "https://example.net/item/1"
    # feedparser exposes RSS 1.0 ``dc:date`` as the updated timestamp; the
    # normalisation layer falls back to it when no publication date exists.
    assert entry.published_at is None
    assert entry.updated_at == datetime(2026, 11, 25, 5, 0, tzinfo=UTC)


def test_parses_unicode_and_extracts_identifiers() -> None:
    feed = parse_feed(_read("unicode_and_ids.xml"))
    assert len(feed.entries) == 2
    first, second = feed.entries
    assert "Investigação" in first.title
    assert first.doi == "10.1234/abc.def"
    assert first.arxiv_id is None
    assert second.arxiv_id == "2411.01234"
    assert second.is_preprint is True


def test_respects_entry_cap() -> None:
    feed = parse_feed(_read("rss2_basic.xml"), max_entries=1)
    assert len(feed.entries) == 1


def test_empty_valid_feed_is_not_an_error() -> None:
    feed = parse_feed(_read("empty_feed.xml"))
    assert feed.entries == ()
    assert feed.is_empty is True
    assert feed.title == "Empty Example"


def test_rejects_dtd_and_entity_declarations() -> None:
    with pytest.raises(ParseError, match="DTD or entity"):
        parse_feed(_read("unsafe_doctype.xml"))


def test_rejects_empty_document() -> None:
    with pytest.raises(ParseError, match="empty feed"):
        parse_feed(b"   \n")


def test_rejects_html_page() -> None:
    with pytest.raises(ParseError):
        parse_feed(b"<html><body><h1>Not a feed</h1></body></html>")


def test_rejects_truncated_document_without_entries() -> None:
    with pytest.raises(ParseError):
        parse_feed(_read("malformed.xml"))


def test_bozo_with_entries_is_tolerated() -> None:
    content = (
        b"<rss version='2.0'><channel><title>Partial</title>"
        b"<item><title>Usable</title><link>https://example.com/u</link></item>"
    )
    feed = parse_feed(content)
    assert len(feed.entries) == 1
    assert feed.bozo_reason is not None


def test_skips_entries_without_a_title() -> None:
    content = (
        b"<rss version='2.0'><channel><title>No title</title>"
        b"<item><link>https://example.com/a</link></item>"
        b"<item><title>Kept</title><link>https://example.com/b</link></item>"
        b"</channel></rss>"
    )
    feed = parse_feed(content)
    assert [entry.title for entry in feed.entries] == ["Kept"]
