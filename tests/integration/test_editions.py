"""Edition freezing, snapshots, history and preview side effects."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from daily_intelligence.configuration import Configuration
from daily_intelligence.database.db import Database
from daily_intelligence.database.repository import Repository
from daily_intelligence.services.editions import EditionService
from daily_intelligence.utils.clock import FrozenClock
from tests.integration.edition_support import (
    EDITION_DATE,
    NOW,
    make_configuration,
    make_database,
    seed,
)


@pytest.fixture
def configuration(config_dir: Path) -> Configuration:
    return make_configuration(config_dir)


@pytest.fixture
def database(tmp_path: Path, frozen_clock: FrozenClock) -> Database:
    return make_database(tmp_path, frozen_clock)


def test_prepare_freezes_edition_snapshots_history_and_outbox(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    result = EditionService(configuration, repository, clock=frozen_clock).prepare()

    assert result.created is True
    assert result.edition["state"] == "prepared"
    assert result.edition["edition_date"] == EDITION_DATE
    assert result.edition["story_count"] == 2
    assert result.edition["article_count"] == 2
    assert result.edition["scheduled_publish_at"] == "2026-11-25T07:00:00Z"
    assert result.edition["cutoff_at"] == "2026-11-25T07:00:00Z"
    assert result.message_count == 1

    rows = repository.edition_articles(result.edition["id"])
    assert len(rows) == 2
    assert {row["title_snapshot"] for row in rows} == {
        "Global summit agrees new climate treaty",
        "Research team maps lunar surface from orbit",
    }
    all_article_ids = {
        str(row["id"]) for row in database.connect().execute("SELECT id FROM articles").fetchall()
    }
    assert {row["article_id"] for row in rows} <= all_article_ids
    assert all(row["title_snapshot"] for row in rows)
    assert all(row["url_snapshot"].startswith("https://") for row in rows)
    assert all(row["source_name_snapshot"] for row in rows)
    assert all(row["published_at_snapshot"] for row in rows)
    assert {row["badge_snapshot"] for row in rows} == {"new"}
    assert any(row["image_url_snapshot"] for row in rows)

    history = database.connect().execute("SELECT * FROM story_history").fetchall()
    assert len(history) == 2
    assert {row["article_id"] for row in history} <= all_article_ids
    assert {row["edition_date"] for row in history} == {EDITION_DATE}

    outbox = repository.outbox(result.edition["id"])
    assert outbox[0]["kind"] == "digest"
    assert all(message["state"] == "pending" for message in outbox)
    assert all(message["payload_hash"] for message in outbox)
    header = json.loads(outbox[0]["payload_json"])
    assert header["allowed_mentions"] == {"parse": []}


def test_prepare_is_idempotent(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    service = EditionService(configuration, repository, clock=frozen_clock)

    first = service.prepare()
    second = service.prepare()

    assert first.created is True
    assert second.created is False
    assert second.edition["id"] == first.edition["id"]
    assert second.message_count == first.message_count
    assert database.connect().execute("SELECT COUNT(*) AS n FROM editions").fetchone()["n"] == 1
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM delivery_messages").fetchone()["n"]
        == first.message_count
    )
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM story_history").fetchone()["n"] == 2
    )


def test_prepare_records_alternate_links_for_a_cluster(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    result = EditionService(configuration, repository, clock=frozen_clock).prepare()
    rows = repository.edition_articles(result.edition["id"])
    alternates = [
        json.loads(row["alternate_links_json"]) for row in rows if row["alternate_links_json"]
    ]
    assert alternates
    assert any(
        any("guardian.example" in link or "bbc.example" in link for link in links)
        for links in alternates
    )


def test_prepare_preserves_original_url_in_snapshot(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    result = EditionService(configuration, repository, clock=frozen_clock).prepare()
    rows = repository.edition_articles(result.edition["id"])
    urls = {row["url_snapshot"] for row in rows}
    assert "https://bbc.example/story?utm_source=rss" in urls


def test_preview_does_not_freeze_or_write_history(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    view = EditionService(configuration, repository, clock=frozen_clock).preview()

    assert view.edition["story_count"] == 2
    assert view.messages[0].kind == "digest"
    counts = (
        database.connect()
        .execute(
            "SELECT (SELECT COUNT(*) FROM editions) AS editions, "
            "(SELECT COUNT(*) FROM story_history) AS history, "
            "(SELECT COUNT(*) FROM delivery_messages) AS messages"
        )
        .fetchone()
    )
    assert counts["editions"] == 0
    assert counts["history"] == 0
    assert counts["messages"] == 0
    # Processing derived state is refreshed; only delivery history is untouched.
    assert (
        database.connect().execute("SELECT COUNT(*) AS n FROM article_scores").fetchone()["n"] > 0
    )


def test_preview_prefers_the_frozen_outbox(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    service = EditionService(configuration, repository, clock=frozen_clock)
    prepared = service.prepare()
    view = service.preview()

    assert view.edition["id"] == prepared.edition["id"]
    outbox = repository.outbox(prepared.edition["id"])
    assert [message.payload_hash for message in view.messages] == [
        message["payload_hash"] for message in outbox
    ]
    assert database.connect().execute("SELECT COUNT(*) AS n FROM editions").fetchone()["n"] == 1


def test_revised_article_is_snapshotted_with_an_update_badge(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = seed(configuration, database)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE articles SET revised_at = ? WHERE id = ?",
            ("2026-11-25T06:30:00Z", ids["Research team maps lunar surface from orbit"]),
        )
    result = EditionService(configuration, repository, clock=frozen_clock).prepare()
    rows = repository.edition_articles(result.edition["id"])
    revised = [
        row
        for row in rows
        if row["article_id"] == ids["Research team maps lunar surface from orbit"]
    ]
    assert revised[0]["badge_snapshot"] == "update"
    payload = json.loads(repository.outbox(result.edition["id"])[0]["payload_json"])
    assert any(
        field["name"].startswith("UPDATE · ")
        for embed in payload.get("embeds", [])
        for field in embed.get("fields", [])
    )


def test_expected_messages_rebuilds_the_frozen_payload_after_live_state_changes(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    service = EditionService(configuration, repository, clock=frozen_clock)
    prepared = service.prepare()
    before = service.expected_messages(EDITION_DATE)
    payload = before[0].payload
    rendered = json.dumps(payload, ensure_ascii=False)
    assert "thumbnail" in rendered
    assert "NEW · " in rendered

    with database.transaction() as connection:
        connection.execute("UPDATE articles SET revised_at = '2026-11-25T08:00:00Z'")
        connection.execute("DELETE FROM story_history")

    after = service.expected_messages(EDITION_DATE)
    assert [message.payload_hash for message in after] == [
        message.payload_hash for message in before
    ]
    outbox = repository.outbox(prepared.edition["id"])
    assert [message.payload_hash for message in after] == [
        str(message["payload_hash"]) for message in outbox
    ]


def test_empty_edition_has_a_single_header_message(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository = Repository(database, clock=frozen_clock)
    repository.sync_sources(configuration.sources)
    result = EditionService(configuration, repository, clock=frozen_clock).prepare()

    assert result.edition["story_count"] == 0
    assert result.message_count == 1
    outbox = repository.outbox(result.edition["id"])
    assert len(outbox) == 1
    assert outbox[0]["kind"] == "digest"


def test_edition_id_is_deterministic(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, _ = seed(configuration, database)
    service = EditionService(configuration, repository, clock=frozen_clock)
    first = service.prepare()
    expected = (
        f"{EDITION_DATE}-{hashlib.sha256(f'primary|{EDITION_DATE}'.encode()).hexdigest()[:8]}"
    )
    assert first.edition["id"] == expected
    assert NOW.isoformat() == "2026-11-25T07:00:00+00:00"


def test_backdated_edition_uses_meaningful_age_labels(
    configuration: Configuration,
    database: Database,
    frozen_clock: FrozenClock,
) -> None:
    repository, ids = seed(configuration, database)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE articles SET published_at = ? WHERE id = ?",
            ("2026-11-25T09:00:00Z", ids["Research team maps lunar surface from orbit"]),
        )
    result = EditionService(configuration, repository, clock=frozen_clock).prepare(
        edition_date="2026-11-24"
    )
    payload = json.loads(repository.outbox(result.edition["id"])[0]["payload_json"])
    texts: list[str] = []
    for embed in payload.get("embeds", []):
        texts.append(str(embed.get("description", "")))
        texts.extend(str(field.get("value", "")) for field in embed.get("fields", []))

    non_empty = [text for text in texts if text]
    assert non_empty
    assert any("3 h" in text for text in non_empty)
    assert not all("1 min" in text for text in non_empty)
