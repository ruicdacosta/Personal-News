"""Collection orchestration with an injected fetcher."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from daily_intelligence.collectors.http import FetchResult
from daily_intelligence.collectors.service import CollectionService
from daily_intelligence.configuration import Configuration, load_config
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import FetchError, UnsafeURLError
from daily_intelligence.utils.clock import FrozenClock

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


@dataclass
class FakeFetcher:
    responses: dict[str, FetchResult | Exception]
    calls: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    deadlines: list[float | None] = field(default_factory=list)

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        deadline_monotonic: float | None = None,
    ) -> FetchResult:
        self.calls.append((url, etag, last_modified))
        self.deadlines.append(deadline_monotonic)
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response


def _ok(url: str, body: bytes, *, status: int = 200) -> FetchResult:
    return FetchResult(
        url=url,
        status_code=status,
        content=body,
        etag='"v1"',
        last_modified="Wed, 25 Nov 2026 06:00:00 GMT",
        not_modified=False,
        attempts=1,
        elapsed_seconds=0.05,
    )


def _not_modified(url: str) -> FetchResult:
    return FetchResult(
        url=url,
        status_code=304,
        content=None,
        etag=None,
        last_modified=None,
        not_modified=True,
        attempts=1,
        elapsed_seconds=0.01,
    )


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    config = load_config(config_dir, environ={})
    ids = ("bbc_world", "science_org_news", "therobotreport")
    by_id = config.source_by_id()
    return replace(config, sources=tuple(by_id[source_id] for source_id in ids))


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    db = Database(tmp_path / "news.sqlite3", clock=frozen_clock)
    db.migrate()
    return db


def _service(
    configuration: Configuration,
    database: Database,
    fetcher: FakeFetcher,
    *,
    clock: FrozenClock,
    ids: list[str] | None = None,
) -> CollectionService:
    sequence = iter(ids or ["run-1", "run-2", "run-3"])
    return CollectionService(
        configuration,
        Repository(database, clock=clock),
        fetcher,
        clock=clock,
        id_factory=lambda: next(sequence),
    )


_COUNT_QUERIES = {
    "articles": "SELECT COUNT(*) AS n FROM articles",
    "article_occurrences": "SELECT COUNT(*) AS n FROM article_occurrences",
    "collection_runs": "SELECT COUNT(*) AS n FROM collection_runs",
    "sources": "SELECT COUNT(*) AS n FROM sources",
}


def _counts(database: Database) -> dict[str, int]:
    connection = database.connect()
    return {
        table: int(connection.execute(query).fetchone()["n"])
        for table, query in _COUNT_QUERIES.items()
    }


def test_collect_persists_articles_and_records_health(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    fetcher = FakeFetcher(
        {
            by_id["bbc_world"].url: _ok(by_id["bbc_world"].url, _fixture("rss2_basic.xml")),
            by_id["science_org_news"].url: _ok(
                by_id["science_org_news"].url, _fixture("empty_feed.xml")
            ),
            by_id["therobotreport"].url: FetchError(
                "HTTP 503 from therobotreport.com", status_code=503
            ),
        }
    )
    repository = Repository(database, clock=frozen_clock)
    report = _service(configuration, database, fetcher, clock=frozen_clock).collect(trigger="test")

    assert report.outcome == "partial"
    assert report.sources_attempted == 3
    assert report.sources_succeeded == 2
    assert report.sources_failed == 1
    assert report.sources_unchanged == 0
    assert report.entries_seen == 2
    assert report.articles_new == 2
    assert report.articles_updated == 0
    assert _counts(database)["articles"] == 2
    assert _counts(database)["article_occurrences"] == 2

    health = repository.health()
    assert health["bbc_world"].last_status_code == 200
    assert health["bbc_world"].etag == '"v1"'
    assert health["bbc_world"].last_entry_count == 2
    assert health["bbc_world"].consecutive_failures == 0
    assert health["science_org_news"].last_status_code == 200
    assert health["science_org_news"].last_entry_count == 0
    assert health["therobotreport"].last_status_code == 503
    assert health["therobotreport"].consecutive_failures == 1
    assert health["therobotreport"].last_error is not None

    runs = repository.recent_runs(1)
    assert runs[0].outcome == "partial"
    assert runs[0].sources_succeeded == 2
    assert runs[0].sources_failed == 1
    assert runs[0].error_summary is not None
    assert "therobotreport" in runs[0].error_summary

    assert all(deadline is not None for deadline in fetcher.deadlines)


def test_second_run_uses_conditional_headers_and_handles_304(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    bbc = by_id["bbc_world"]
    responses: dict[str, FetchResult | Exception] = {
        bbc.url: _ok(bbc.url, _fixture("rss2_basic.xml")),
        by_id["science_org_news"].url: _ok(
            by_id["science_org_news"].url, _fixture("empty_feed.xml")
        ),
        by_id["therobotreport"].url: _ok(by_id["therobotreport"].url, _fixture("empty_feed.xml")),
    }
    fetcher = FakeFetcher(responses)
    service = _service(configuration, database, fetcher, clock=frozen_clock, ids=["run-1", "run-2"])

    first = service.collect()
    assert first.sources_succeeded == 3
    assert _counts(database)["articles"] == 2

    responses[bbc.url] = _not_modified(bbc.url)
    second = service.collect()

    assert second.sources_unchanged == 1
    assert second.sources_succeeded == 2
    assert _counts(database)["articles"] == 2
    conditional = [call for call in fetcher.calls if call[0] == bbc.url][-1]
    assert conditional[1] == '"v1"'
    assert conditional[2] == "Wed, 25 Nov 2026 06:00:00 GMT"

    health = Repository(database, clock=frozen_clock).health()
    assert health["bbc_world"].etag == '"v1"'
    assert health["bbc_world"].last_status_code == 304


def test_same_story_from_two_sources_is_one_article(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    body = _fixture("rss2_basic.xml")
    fetcher = FakeFetcher(
        {
            by_id["bbc_world"].url: _ok(by_id["bbc_world"].url, body),
            by_id["science_org_news"].url: _ok(by_id["science_org_news"].url, body),
            by_id["therobotreport"].url: _ok(
                by_id["therobotreport"].url, _fixture("empty_feed.xml")
            ),
        }
    )
    report = _service(configuration, database, fetcher, clock=frozen_clock).collect()

    assert report.sources_succeeded == 3
    assert report.articles_new == 2
    counts = _counts(database)
    assert counts["articles"] == 2
    assert counts["article_occurrences"] == 4


def test_changed_entry_is_recorded_as_an_update(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    bbc = by_id["bbc_world"]
    first_body = (
        b"<rss version='2.0'><channel><title>T</title>"
        b"<item><title>Original title</title>"
        b"<link>https://example.com/news/update-me</link>"
        b"<guid>update-guid</guid><description>First summary</description></item>"
        b"</channel></rss>"
    )
    second_body = (
        b"<rss version='2.0'><channel><title>T</title>"
        b"<item><title>Revised title</title>"
        b"<link>https://example.com/news/update-me</link>"
        b"<guid>update-guid</guid><description>Revised summary</description></item>"
        b"</channel></rss>"
    )
    responses: dict[str, FetchResult | Exception] = {
        bbc.url: _ok(bbc.url, first_body),
        by_id["science_org_news"].url: _ok(
            by_id["science_org_news"].url, _fixture("empty_feed.xml")
        ),
        by_id["therobotreport"].url: _ok(by_id["therobotreport"].url, _fixture("empty_feed.xml")),
    }
    fetcher = FakeFetcher(responses)
    service = _service(configuration, database, fetcher, clock=frozen_clock, ids=["run-1", "run-2"])

    service.collect()
    responses[bbc.url] = _ok(bbc.url, second_body)
    second = service.collect()

    assert second.articles_new == 0
    assert second.articles_updated == 1
    assert _counts(database)["articles"] == 1
    row = database.connect().execute("SELECT title, is_update FROM article_occurrences").fetchone()
    assert row["title"] == "Revised title"
    assert row["is_update"] == 1


def test_parse_failure_is_isolated(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    fetcher = FakeFetcher(
        {
            by_id["bbc_world"].url: _ok(by_id["bbc_world"].url, b"<html>not a feed</html>"),
            by_id["science_org_news"].url: _ok(
                by_id["science_org_news"].url, _fixture("empty_feed.xml")
            ),
            by_id["therobotreport"].url: _ok(
                by_id["therobotreport"].url, _fixture("empty_feed.xml")
            ),
        }
    )
    report = _service(configuration, database, fetcher, clock=frozen_clock).collect()

    assert report.sources_failed == 1
    assert report.sources_succeeded == 2
    assert report.outcome == "partial"
    health = Repository(database, clock=frozen_clock).health()
    assert health["bbc_world"].consecutive_failures == 1


def test_unsafe_url_is_recorded_as_a_failure(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    fetcher = FakeFetcher(
        {
            by_id["bbc_world"].url: UnsafeURLError("blocked by policy"),
            by_id["science_org_news"].url: _ok(
                by_id["science_org_news"].url, _fixture("empty_feed.xml")
            ),
            by_id["therobotreport"].url: _ok(
                by_id["therobotreport"].url, _fixture("empty_feed.xml")
            ),
        }
    )
    report = _service(configuration, database, fetcher, clock=frozen_clock).collect()

    assert report.sources_failed == 1
    failed = next(item for item in report.outcomes if item.status == "failed")
    assert failed.http_status is None
    assert "blocked" in (failed.error or "")


def test_all_sources_failing_is_reported_as_failed(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    fetcher = FakeFetcher(
        {source.url: FetchError("network down") for source in configuration.sources}
    )
    report = _service(configuration, database, fetcher, clock=frozen_clock).collect()

    assert report.outcome == "failed"
    assert report.sources_failed == 3
    assert report.articles_new == 0


def test_report_serialises_to_json_friendly_values(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    by_id = configuration.source_by_id()
    fetcher = FakeFetcher(
        {
            by_id["bbc_world"].url: _ok(by_id["bbc_world"].url, _fixture("rss2_basic.xml")),
            by_id["science_org_news"].url: _ok(
                by_id["science_org_news"].url, _fixture("empty_feed.xml")
            ),
            by_id["therobotreport"].url: _ok(
                by_id["therobotreport"].url, _fixture("empty_feed.xml")
            ),
        }
    )
    report = _service(configuration, database, fetcher, clock=frozen_clock).collect()
    payload = report.to_dict()

    assert payload["started_at"] == "2026-11-25T07:00:00Z"
    assert payload["finished_at"] == "2026-11-25T07:00:00Z"
    assert payload["outcome"] == "ok"
    assert len(payload["outcomes"]) == 3
    assert payload["outcomes"][0]["source_id"] == "bbc_world"
    assert all(outcome["status"] == "succeeded" for outcome in payload["outcomes"])
