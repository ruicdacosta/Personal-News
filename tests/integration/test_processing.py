"""Processing pipeline against a real SQLite database."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from daily_intelligence.collectors.feed import ParsedEntry
from daily_intelligence.configuration import Configuration, load_config
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.processing.articles import normalize_entry
from daily_intelligence.services.processing import ProcessingService
from daily_intelligence.utils.clock import FrozenClock
from daily_intelligence.utils.timeutil import format_utc

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    config = load_config(config_dir, environ={})
    by_id = config.source_by_id()
    ids = ("bbc_world", "guardian_world", "science_org_news")
    return replace(config, sources=tuple(by_id[source_id] for source_id in ids))


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    db = Database(tmp_path / "news.sqlite3", clock=frozen_clock)
    db.migrate()
    return db


def _entry(title: str, link: str, guid: str) -> ParsedEntry:
    return ParsedEntry(
        title=title,
        link=link,
        guid=guid,
        guid_hash=guid.encode().hex().ljust(32, "0")[:32],
        summary_html=None,
        published_at=NOW - timedelta(hours=1),
        updated_at=None,
    )


def _seed(configuration: Configuration, database: Database) -> tuple[Repository, dict[str, str]]:
    repository = Repository(database, clock=FrozenClock(NOW))
    repository.sync_sources(configuration.sources)
    by_id = configuration.source_by_id()
    shared_title = "Global summit agrees new climate treaty"
    entries = {
        "bbc_world": [
            _entry(shared_title, "https://bbc.example/story?utm_source=rss", "bbc-1"),
        ],
        "guardian_world": [
            _entry(shared_title, "https://guardian.example/story", "guardian-1"),
        ],
        "science_org_news": [
            _entry(
                "Research team maps lunar surface from orbit",
                "https://nasa.example/story",
                "nasa-1",
            ),
        ],
    }
    for source_id, source_entries in entries.items():
        source = by_id[source_id]
        articles = tuple(
            article
            for article in (
                normalize_entry(
                    entry,
                    source,
                    now=NOW,
                    future_tolerance_hours=2,
                )
                for entry in source_entries
            )
            if article is not None
        )
        repository.persist_articles(source_id, articles, now=NOW)
    ids = {
        row["title"]: str(row["id"])
        for row in database.connect().execute("SELECT id, title FROM articles")
    }
    return repository, ids


def test_processing_persists_classifications_scores_and_clusters(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = _seed(configuration, database)
    service = ProcessingService(configuration, repository, clock=frozen_clock)

    report = service.run()

    assert report.candidate_articles == 3
    assert report.classifications == 3 * len(configuration.enabled_categories())
    assert report.scores > 0
    assert report.clusters == 2
    assert report.selection.story_count == 2
    selected_titles = {story.article.title for story in report.selection.stories}
    assert "Global summit agrees new climate treaty" in selected_titles
    assert "Research team maps lunar surface from orbit" in selected_titles

    counts = {
        table: database.connect()
        .execute(f"SELECT COUNT(*) AS n FROM {table}")  # noqa: S608 - fixed table names
        .fetchone()["n"]
        for table in ("article_categories", "article_scores", "story_clusters", "cluster_members")
    }
    assert counts["article_categories"] == report.classifications
    assert counts["article_scores"] == report.scores
    assert counts["story_clusters"] == 2
    assert counts["cluster_members"] == 3

    shared_id = ids["Global summit agrees new climate treaty"]
    explanation = repository.explain_article(shared_id)
    assert explanation is not None
    assert explanation["categories"]
    assert explanation["scores"]
    assert any(row["decision"] == "accepted" for row in explanation["categories"])
    assert all("relevance" in row for row in explanation["scores"])


def test_processing_is_deterministic(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = _seed(configuration, database)
    service = ProcessingService(configuration, repository, clock=frozen_clock)

    first = service.run()
    second = service.run()

    assert [
        (story.cluster_id, story.article.id, story.category_id, story.score)
        for story in first.selection.stories
    ] == [
        (story.cluster_id, story.article.id, story.category_id, story.score)
        for story in second.selection.stories
    ]


def test_candidate_articles_excludes_disabled_sources(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = _seed(configuration, database)
    by_id = configuration.source_by_id()
    # Simulate removing a feed from the inventory: sync_sources disables it but
    # keeps its rows for history and immutable editions.
    repository.sync_sources((by_id["bbc_world"], by_id["guardian_world"]))

    articles = repository.candidate_articles(since=NOW - timedelta(days=7), limit=10)

    assert ids["Research team maps lunar surface from orbit"] not in {
        article.id for article in articles
    }


def test_history_suppresses_a_story(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = _seed(configuration, database)
    science_id = ids["Research team maps lunar surface from orbit"]
    articles = repository.candidate_articles(since=NOW - timedelta(days=7), limit=10)
    fingerprint = next(article.fingerprint for article in articles if article.id == science_id)
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO story_history (
                fingerprint, article_id, edition_date, category_id, title, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (fingerprint, science_id, "2026-11-25", "scientific", "Research team", format_utc(NOW)),
        )

    report = ProcessingService(configuration, repository, clock=frozen_clock).run()

    assert all(story.article.id != science_id for story in report.selection.stories)
    assert any(
        item.article_id == science_id and item.reason == "suppressed_by_history"
        for item in report.selection.rejected
    )


def test_explain_article_returns_none_for_unknown_id(
    configuration: Configuration,
    database: Database,
) -> None:
    repository, _ = _seed(configuration, database)
    assert repository.explain_article("missing") is None


def test_explain_score_cli_prints_stored_explanation(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from daily_intelligence.cli import main

    repository, ids = _seed(configuration, database)
    ProcessingService(configuration, repository, clock=frozen_clock).run()
    article_id = ids["Research team maps lunar surface from orbit"]
    database.close()
    monkeypatch.setenv("DI_DATABASE_PATH", str(database.path))

    assert (
        main(
            [
                "--config-dir",
                str(config_dir),
                "explain-score",
                article_id,
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["article"]["id"] == article_id
    assert any(row["category_id"] == "scientific" for row in payload["categories"])
    assert any(row["category_id"] == "scientific" for row in payload["scores"])
