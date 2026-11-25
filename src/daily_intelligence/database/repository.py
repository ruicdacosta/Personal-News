"""Repository layer: all SQL lives here, parameterised and explicit."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from daily_intelligence.configuration import SourceConfig
from daily_intelligence.database.db import Database
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import format_utc


@dataclass(frozen=True)
class SourceHealth:
    source_id: str
    etag: str | None
    last_modified: str | None
    last_attempt_at: str | None
    last_success_at: str | None
    last_status_code: int | None
    last_error: str | None
    consecutive_failures: int
    total_failures: int
    total_successes: int
    last_entry_count: int | None


@dataclass(frozen=True)
class CollectionRunSummary:
    id: str
    slot: str
    trigger: str
    started_at: str
    finished_at: str | None
    outcome: str
    sources_succeeded: int
    sources_failed: int
    sources_unchanged: int
    entries_seen: int
    articles_new: int
    articles_updated: int
    error_summary: str | None


class Repository:
    def __init__(self, database: Database, *, clock: Clock | None = None) -> None:
        self.db = database
        self.clock = clock or SystemClock()

    # -- sources ------------------------------------------------------------

    def sync_sources(self, sources: tuple[SourceConfig, ...]) -> None:
        """Upsert configured sources and disable ones that disappeared.

        Source rows are retained so that historical occurrences and editions keep
        their attribution.
        """
        now = format_utc(self.clock.now())
        with self.db.transaction() as connection:
            configured_ids: list[str] = []
            for source in sources:
                configured_ids.append(source.id)
                connection.execute(
                    """
                    INSERT INTO sources (
                        id, name, url, homepage, language, source_type, weight, enabled,
                        categories_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name = excluded.name,
                        url = excluded.url,
                        homepage = excluded.homepage,
                        language = excluded.language,
                        source_type = excluded.source_type,
                        weight = excluded.weight,
                        enabled = excluded.enabled,
                        categories_json = excluded.categories_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        source.id,
                        source.name,
                        source.url,
                        source.homepage,
                        source.language,
                        source.type,
                        source.weight,
                        1 if source.enabled else 0,
                        json.dumps(sorted(source.categories)),
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO source_health (source_id, updated_at) VALUES (?, ?)
                    ON CONFLICT(source_id) DO NOTHING
                    """,
                    (source.id, now),
                )
            if configured_ids:
                placeholders = ",".join("?" for _ in configured_ids)
                # Only placeholders are interpolated; ids are bound parameters.
                connection.execute(
                    f"UPDATE sources SET enabled = 0, updated_at = ? "  # noqa: S608
                    f"WHERE id NOT IN ({placeholders}) AND enabled = 1",
                    (now, *configured_ids),
                )

    def health(self) -> dict[str, SourceHealth]:
        rows = self.db.connect().execute("SELECT * FROM source_health").fetchall()
        return {
            str(row["source_id"]): SourceHealth(
                source_id=str(row["source_id"]),
                etag=row["etag"],
                last_modified=row["last_modified"],
                last_attempt_at=row["last_attempt_at"],
                last_success_at=row["last_success_at"],
                last_status_code=row["last_status_code"],
                last_error=row["last_error"],
                consecutive_failures=int(row["consecutive_failures"]),
                total_failures=int(row["total_failures"]),
                total_successes=int(row["total_successes"]),
                last_entry_count=row["last_entry_count"],
            )
            for row in rows
        }

    def enabled_source_ids(self) -> tuple[str, ...]:
        rows = (
            self.db.connect()
            .execute("SELECT id FROM sources WHERE enabled = 1 ORDER BY id")
            .fetchall()
        )
        return tuple(str(row["id"]) for row in rows)

    def source_names(self) -> dict[str, str]:
        rows = self.db.connect().execute("SELECT id, name FROM sources").fetchall()
        return {str(row["id"]): str(row["name"]) for row in rows}

    # -- collection runs ----------------------------------------------------

    def start_collection_run(self, run_id: str, slot: str, trigger: str) -> None:
        now = format_utc(self.clock.now())
        with self.db.transaction() as connection:
            connection.execute(
                """
                INSERT INTO collection_runs (id, slot, trigger, started_at, outcome)
                VALUES (?, ?, ?, ?, 'running')
                """,
                (run_id, slot, trigger, now),
            )

    def finish_collection_run(
        self,
        run_id: str,
        *,
        outcome: str,
        sources_attempted: int,
        sources_succeeded: int,
        sources_failed: int,
        sources_unchanged: int,
        entries_seen: int,
        articles_new: int,
        articles_updated: int,
        error_summary: str | None = None,
    ) -> None:
        with self.db.transaction() as connection:
            connection.execute(
                """
                UPDATE collection_runs SET
                    finished_at = ?, outcome = ?, sources_attempted = ?, sources_succeeded = ?,
                    sources_failed = ?, sources_unchanged = ?, entries_seen = ?,
                    articles_new = ?, articles_updated = ?, error_summary = ?
                WHERE id = ?
                """,
                (
                    format_utc(self.clock.now()),
                    outcome,
                    sources_attempted,
                    sources_succeeded,
                    sources_failed,
                    sources_unchanged,
                    entries_seen,
                    articles_new,
                    articles_updated,
                    error_summary,
                    run_id,
                ),
            )

    def recent_runs(self, limit: int = 10) -> tuple[CollectionRunSummary, ...]:
        rows = (
            self.db.connect()
            .execute("SELECT * FROM collection_runs ORDER BY started_at DESC LIMIT ?", (limit,))
            .fetchall()
        )
        return tuple(
            CollectionRunSummary(
                id=str(row["id"]),
                slot=str(row["slot"]),
                trigger=str(row["trigger"]),
                started_at=str(row["started_at"]),
                finished_at=row["finished_at"],
                outcome=str(row["outcome"]),
                sources_succeeded=int(row["sources_succeeded"]),
                sources_failed=int(row["sources_failed"]),
                sources_unchanged=int(row["sources_unchanged"]),
                entries_seen=int(row["entries_seen"]),
                articles_new=int(row["articles_new"]),
                articles_updated=int(row["articles_updated"]),
                error_summary=row["error_summary"],
            )
            for row in rows
        )

    # -- editions and delivery ---------------------------------------------

    def latest_edition(self) -> dict[str, Any] | None:
        row = (
            self.db.connect()
            .execute("SELECT * FROM editions ORDER BY edition_date DESC, created_at DESC LIMIT 1")
            .fetchone()
        )
        return dict(row) if row else None

    def edition_by_date(self, edition_date: str) -> dict[str, Any] | None:
        row = (
            self.db.connect()
            .execute(
                "SELECT * FROM editions WHERE edition_date = ? ORDER BY created_at DESC LIMIT 1",
                (edition_date,),
            )
            .fetchone()
        )
        return dict(row) if row else None

    def delivery_state_counts(self) -> dict[str, int]:
        rows = (
            self.db.connect()
            .execute("SELECT state, COUNT(*) AS n FROM delivery_messages GROUP BY state")
            .fetchall()
        )
        return {str(row["state"]): int(row["n"]) for row in rows}

    def ambiguous_messages(self) -> tuple[dict[str, Any], ...]:
        rows = (
            self.db.connect()
            .execute(
                """
            SELECT id, edition_id, message_index, kind, state, attempt_count, last_error
            FROM delivery_messages WHERE state IN ('ambiguous', 'sending') ORDER BY created_at
            """
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

    # -- summary ------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        counts = self.db.table_counts()
        latest = self.latest_edition()
        return {
            "counts": counts,
            "database_size_bytes": self.db.database_size_bytes(),
            "schema_version": self.db.schema_version(),
            "delivery_states": self.delivery_state_counts(),
            "latest_edition": latest,
            "recent_runs": [run.__dict__ for run in self.recent_runs(5)],
            "state": self.db.state_snapshot(),
        }


def connect_readonly(database_path: str | Path, *, busy_timeout_ms: int = 2000) -> Database:
    return Database(database_path, busy_timeout_ms=busy_timeout_ms, read_only=True)


__all__ = ["CollectionRunSummary", "Repository", "SourceHealth", "connect_readonly"]
