"""Shared fixtures for edition and delivery integration tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from daily_intelligence.collectors.feed import ParsedEntry
from daily_intelligence.configuration import (
    Configuration,
    DiscordSection,
    PublicationSection,
    load_config,
)
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.processing.articles import normalize_entry
from daily_intelligence.utils.clock import FrozenClock

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)
EDITION_DATE = "2026-11-25"


def make_configuration(config_dir: Path) -> Configuration:
    config = load_config(config_dir, environ={})
    by_id = config.source_by_id()
    ids = ("bbc_world", "guardian_world", "science_org_news")
    return replace(config, sources=tuple(by_id[source_id] for source_id in ids))


def armed_configuration(
    config: Configuration,
    *,
    max_retries: int = 2,
    retry_base_seconds: float = 0.01,
    retry_max_seconds: float = 0.05,
) -> Configuration:
    publication = PublicationSection(
        enabled=True,
        discord=DiscordSection(
            max_retries=max_retries,
            retry_base_seconds=retry_base_seconds,
            retry_max_seconds=retry_max_seconds,
        ),
    )
    settings = config.settings.model_copy(update={"publication": publication})
    return replace(config, settings=settings)


def make_database(tmp_path: Path, clock: FrozenClock) -> Database:
    database = Database(tmp_path / "news.sqlite3", clock=clock)
    database.migrate()
    return database


def _entry(
    title: str,
    link: str,
    guid: str,
    *,
    summary: str | None = None,
    published_at: datetime | None = None,
    image_url: str | None = None,
) -> ParsedEntry:
    return ParsedEntry(
        title=title,
        link=link,
        guid=guid,
        guid_hash=guid.encode().hex().ljust(32, "0")[:32],
        summary_html=summary,
        published_at=published_at or NOW - timedelta(hours=1),
        updated_at=None,
        image_url=image_url,
    )


def seed(config: Configuration, database: Database) -> tuple[Repository, dict[str, str]]:
    repository = Repository(database, clock=FrozenClock(NOW))
    repository.sync_sources(config.sources)
    by_id = config.source_by_id()
    shared_title = "Global summit agrees new climate treaty"
    entries = {
        "bbc_world": [
            _entry(
                shared_title,
                "https://bbc.example/story?utm_source=rss",
                "bbc-1",
                summary="<p>World leaders signed a new <b>climate treaty</b> today.</p>",
                image_url="https://cdn.example/climate.jpg",
            ),
        ],
        "guardian_world": [
            _entry(
                shared_title,
                "https://guardian.example/story",
                "guardian-1",
                image_url="https://cdn.example/climate-guardian.jpg",
            ),
        ],
        "science_org_news": [
            _entry(
                "Research team maps lunar surface from orbit",
                "https://nasa.example/story",
                "nasa-1",
                summary="<p>The spacecraft entered a stable lunar orbit.</p>",
            ),
        ],
    }
    for source_id, source_entries in entries.items():
        source = by_id[source_id]
        articles = tuple(
            article
            for article in (
                normalize_entry(entry, source, now=NOW, future_tolerance_hours=2)
                for entry in source_entries
            )
            if article is not None
        )
        repository.persist_articles(source_id, articles, now=NOW)
    ids = {
        str(row["title"]): str(row["id"])
        for row in database.connect().execute("SELECT id, title FROM articles")
    }
    return repository, ids
