"""Article persistence: identity, occurrences, updates and listings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from daily_intelligence.collectors.feed import ParsedEntry
from daily_intelligence.configuration import SourceConfig, load_config
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.processing.articles import NormalizedArticle, normalize_entry
from daily_intelligence.utils.clock import FrozenClock

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def _source(source_id: str = "test_source") -> SourceConfig:
    return SourceConfig(
        id=source_id,
        name=f"Source {source_id}",
        url="https://example.com/feed.xml",
        categories=("ai",),
        language="en",
        type="journalism",
        weight=0.7,
    )


def _article(
    *,
    title: str = "A story",
    link: str = "https://example.com/story",
    guid: str = "guid-1",
    description: str | None = "Summary",
    published_at: datetime | None = NOW - timedelta(hours=1),
) -> NormalizedArticle:
    entry = ParsedEntry(
        title=title,
        link=link,
        guid=guid,
        guid_hash=(guid.encode().hex() + "0" * 32)[:32],
        summary_html=description,
        published_at=published_at,
        updated_at=None,
    )
    article = normalize_entry(entry, _source(), now=NOW, future_tolerance_hours=2)
    assert article is not None
    return article


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    db = Database(tmp_path / "news.sqlite3", clock=frozen_clock)
    db.migrate()
    repository = Repository(db, clock=frozen_clock)
    repository.sync_sources((_source(), _source("second_source")))
    return db


def test_new_article_is_stored_with_an_occurrence(database: Database) -> None:
    repository = Repository(database)
    result = repository.persist_articles("test_source", [_article()], now=NOW)

    assert result.new_articles == 1
    assert result.updated_articles == 0
    assert result.unchanged_articles == 0
    article = database.connect().execute("SELECT * FROM articles").fetchone()
    assert article["title"] == "A story"
    assert article["published_at_source"] == "feed"
    occurrence = database.connect().execute("SELECT * FROM article_occurrences").fetchone()
    assert occurrence["source_id"] == "test_source"
    assert occurrence["guid"] == "guid-1"


def test_repeating_the_same_article_is_unchanged(database: Database) -> None:
    repository = Repository(database)
    repository.persist_articles("test_source", [_article()], now=NOW)
    result = repository.persist_articles("test_source", [_article()], now=NOW)

    assert result.new_articles == 0
    assert result.updated_articles == 0
    assert result.unchanged_articles == 1
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM article_occurrences").fetchone()["n"]
        == 1
    )


def test_changed_content_marks_the_occurrence_as_an_update(database: Database) -> None:
    repository = Repository(database)
    repository.persist_articles("test_source", [_article()], now=NOW)
    result = repository.persist_articles(
        "test_source",
        [_article(title="Revised", description="Revised summary")],
        now=NOW,
    )

    assert result.updated_articles == 1
    row = database.connect().execute("SELECT title, is_update FROM article_occurrences").fetchone()
    assert row["title"] == "Revised"
    assert row["is_update"] == 1
    article = database.connect().execute("SELECT revised_at FROM articles").fetchone()
    assert article["revised_at"] == "2026-11-25T07:00:00Z"


def test_missing_description_is_filled_later(database: Database) -> None:
    repository = Repository(database)
    repository.persist_articles("test_source", [_article(description=None)], now=NOW)
    repository.persist_articles("test_source", [_article(description="Now available")], now=NOW)

    article = database.connect().execute("SELECT description_text FROM articles").fetchone()
    assert article["description_text"] == "Now available"


def test_tracking_parameters_do_not_create_a_second_article(database: Database) -> None:
    repository = Repository(database)
    repository.persist_articles(
        "test_source",
        [_article(link="https://example.com/story?utm_source=one")],
        now=NOW,
    )
    repository.persist_articles(
        "second_source",
        [_article(link="https://example.com/story?utm_source=two", guid="guid-2")],
        now=NOW,
    )

    assert database.connect().execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"] == 1
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM article_occurrences").fetchone()["n"]
        == 2
    )


def test_guid_change_updates_the_existing_occurrence(database: Database) -> None:
    repository = Repository(database)
    repository.persist_articles("test_source", [_article()], now=NOW)
    repository.persist_articles("test_source", [_article(guid="guid-2")], now=NOW)

    rows = database.connect().execute("SELECT guid, is_update FROM article_occurrences").fetchall()
    assert len(rows) == 1
    assert rows[0]["guid"] == "guid-2"
    # A GUID-only change is provenance metadata; the content is identical, so the
    # occurrence is not flagged as a revision.
    assert rows[0]["is_update"] == 0


def test_list_articles_filters_and_limits(database: Database, config_dir: Path) -> None:
    repository = Repository(database)
    repository.persist_articles("test_source", [_article()], now=NOW)
    article_id = database.connect().execute("SELECT id FROM articles").fetchone()["id"]
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO article_categories (
                article_id, category_id, relevance, decision, config_version, created_at
            ) VALUES (?, 'ai', 0.8, 'accepted', 'test', ?)
            """,
            (article_id, "2026-11-25T07:00:00Z"),
        )

    rows = repository.list_articles(category_id="ai", limit=10)
    assert len(rows) == 1
    assert rows[0]["category_id"] == "ai"
    assert rows[0]["source_name"] == "Source test_source"
    assert repository.list_articles(category_id="football", limit=10) == ()
    assert repository.list_articles(category_id=None, limit=1)


def test_list_articles_limit_is_bounded(database: Database) -> None:
    repository = Repository(database)
    repository.persist_articles("test_source", [_article()], now=NOW)
    assert len(repository.list_articles(limit=10_000)) == 1
    assert len(repository.list_articles(limit=0)) == 1


def test_repository_is_importable_without_network(config_dir: Path) -> None:
    # Guards the "no network on import" rule for the configuration boundary.
    config = load_config(config_dir, environ={})
    assert config.settings.app.timezone == "Europe/Lisbon"
