"""Repository layer: all SQL lives here, parameterised and explicit."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from daily_intelligence.configuration import SourceConfig
from daily_intelligence.database.db import Database
from daily_intelligence.processing.articles import NormalizedArticle
from daily_intelligence.processing.classification import CategoryClassification
from daily_intelligence.processing.clustering import StoryCluster
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.scoring import ArticleScore
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import format_utc, parse_utc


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
class PersistResult:
    new_articles: int
    updated_articles: int
    unchanged_articles: int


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

        Source rows are retained so historical occurrences and editions keep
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

    # -- articles -----------------------------------------------------------

    def persist_articles(
        self,
        source_id: str,
        articles: Sequence[NormalizedArticle],
        *,
        now: datetime,
    ) -> PersistResult:
        """Store normalised articles and their occurrences in one transaction."""
        now_text = format_utc(now)
        new_articles = 0
        updated_articles = 0
        unchanged_articles = 0
        with self.db.transaction() as connection:
            for article in articles:
                existing = connection.execute(
                    """
                    SELECT id, description_text, image_url, doi, arxiv_id, updated_at_feed
                    FROM articles WHERE canonical_url_hash = ?
                    """,
                    (article.canonical_url_hash,),
                ).fetchone()

                if existing is None:
                    article_id = article.article_id
                    connection.execute(
                        """
                        INSERT INTO articles (
                            id, canonical_url, canonical_url_hash, original_url, title,
                            normalized_title, title_hash, description, description_text,
                            authors, tags, language, published_at, published_at_source,
                            updated_at_feed, first_seen_at, last_seen_at, collected_at,
                            image_url, doi, arxiv_id, is_preprint, source_type, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            article_id,
                            article.canonical_url,
                            article.canonical_url_hash,
                            article.original_url,
                            article.title,
                            article.normalized_title,
                            article.title_hash,
                            article.description_html,
                            article.description_text,
                            json.dumps(list(article.authors)),
                            json.dumps(list(article.tags)),
                            article.language,
                            format_utc(article.published_at),
                            article.published_at_source,
                            format_utc(article.updated_at_feed)
                            if article.updated_at_feed
                            else None,
                            now_text,
                            now_text,
                            now_text,
                            article.image_url,
                            article.doi,
                            article.arxiv_id,
                            1 if article.is_preprint else 0,
                            article.source_type,
                            now_text,
                        ),
                    )
                    new_articles += 1
                else:
                    article_id = str(existing["id"])
                    assignments = ["last_seen_at = ?", "collected_at = ?"]
                    parameters: list[object] = [now_text, now_text]
                    if not existing["description_text"] and article.description_text:
                        assignments.extend(["description_text = ?", "description = ?"])
                        parameters.extend([article.description_text, article.description_html])
                    for column, value in (
                        ("image_url", article.image_url),
                        ("doi", article.doi),
                        ("arxiv_id", article.arxiv_id),
                    ):
                        if not existing[column] and value:
                            assignments.append(f"{column} = ?")
                            parameters.append(value)
                    if article.updated_at_feed is not None:
                        incoming = format_utc(article.updated_at_feed)
                        stored = existing["updated_at_feed"]
                        if stored is None or incoming > str(stored):
                            assignments.append("updated_at_feed = ?")
                            parameters.append(incoming)
                    parameters.append(article_id)
                    connection.execute(
                        f"UPDATE articles SET {', '.join(assignments)} WHERE id = ?",  # noqa: S608
                        tuple(parameters),
                    )

                changed = self._upsert_occurrence(
                    connection,
                    source_id=source_id,
                    article_id=article_id,
                    article=article,
                    now_text=now_text,
                )
                if changed is True:
                    updated_articles += 1
                    connection.execute(
                        "UPDATE articles SET revised_at = ? WHERE id = ?",
                        (now_text, article_id),
                    )
                elif changed is False:
                    unchanged_articles += 1

        return PersistResult(
            new_articles=new_articles,
            updated_articles=updated_articles,
            unchanged_articles=unchanged_articles,
        )

    def _upsert_occurrence(
        self,
        connection: sqlite3.Connection,
        *,
        source_id: str,
        article_id: str,
        article: NormalizedArticle,
        now_text: str,
    ) -> bool | None:
        row = None
        if article.guid_hash:
            row = connection.execute(
                """
                SELECT id, article_id, content_hash FROM article_occurrences
                WHERE source_id = ? AND guid_hash = ?
                """,
                (source_id, article.guid_hash),
            ).fetchone()
        if row is None:
            row = connection.execute(
                """
                SELECT id, article_id, content_hash FROM article_occurrences
                WHERE article_id = ? AND source_id = ?
                """,
                (article_id, source_id),
            ).fetchone()

        values = (
            article.guid,
            article.guid_hash,
            article.original_url,
            article.title,
            article.description_html,
            json.dumps(list(article.authors)),
            json.dumps(list(article.tags)),
            article.language,
            format_utc(article.published_at),
            format_utc(article.updated_at_feed) if article.updated_at_feed else None,
        )
        insert_sql = """
            INSERT INTO article_occurrences (
                source_id, article_id, guid, guid_hash, link, title, summary, authors,
                tags, language, published_at, updated_at, first_seen_at, last_seen_at,
                collected_at, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

        if row is None:
            connection.execute(
                insert_sql,
                (
                    source_id,
                    article_id,
                    *values,
                    now_text,
                    now_text,
                    now_text,
                    article.content_hash,
                ),
            )
            return None

        is_update = str(row["content_hash"]) != article.content_hash
        try:
            connection.execute(
                """
                UPDATE article_occurrences SET
                    article_id = ?, guid = ?, guid_hash = ?, link = ?, title = ?,
                    summary = ?, authors = ?, tags = ?, language = ?, published_at = ?,
                    updated_at = ?, last_seen_at = ?, collected_at = ?, content_hash = ?,
                    is_update = ?
                WHERE id = ?
                """,
                (
                    article_id,
                    *values,
                    now_text,
                    now_text,
                    article.content_hash,
                    1 if is_update else 0,
                    int(row["id"]),
                ),
            )
        except sqlite3.IntegrityError:
            # The same GUID now resolves to an article this source already has an
            # occurrence for. Drop the stale row rather than duplicating provenance.
            connection.execute("DELETE FROM article_occurrences WHERE id = ?", (int(row["id"]),))
            connection.execute(
                insert_sql,
                (
                    source_id,
                    article_id,
                    *values,
                    now_text,
                    now_text,
                    now_text,
                    article.content_hash,
                ),
            )
        return is_update

    def mark_source_success(
        self,
        source_id: str,
        *,
        status_code: int,
        etag: str | None,
        last_modified: str | None,
        entry_count: int,
        now: datetime,
    ) -> None:
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            connection.execute(
                """
                UPDATE source_health SET
                    etag = ?, last_modified = ?, last_attempt_at = ?, last_success_at = ?,
                    last_status_code = ?, last_error = NULL, consecutive_failures = 0,
                    total_successes = total_successes + 1, last_entry_count = ?,
                    updated_at = ?
                WHERE source_id = ?
                """,
                (
                    etag,
                    last_modified,
                    now_text,
                    now_text,
                    status_code,
                    entry_count,
                    now_text,
                    source_id,
                ),
            )

    def mark_source_unchanged(self, source_id: str, *, status_code: int, now: datetime) -> None:
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            connection.execute(
                """
                UPDATE source_health SET
                    last_attempt_at = ?, last_success_at = ?, last_status_code = ?,
                    last_error = NULL, consecutive_failures = 0,
                    total_successes = total_successes + 1, updated_at = ?
                WHERE source_id = ?
                """,
                (now_text, now_text, status_code, now_text, source_id),
            )

    def mark_source_failure(
        self,
        source_id: str,
        *,
        error: str,
        status_code: int | None,
        now: datetime,
    ) -> None:
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            connection.execute(
                """
                UPDATE source_health SET
                    last_attempt_at = ?, last_status_code = ?, last_error = ?,
                    consecutive_failures = consecutive_failures + 1,
                    total_failures = total_failures + 1, updated_at = ?
                WHERE source_id = ?
                """,
                (now_text, status_code, error[:500], now_text, source_id),
            )

    # -- articles -----------------------------------------------------------

    def list_articles(
        self,
        *,
        category_id: str | None = None,
        limit: int = 20,
    ) -> tuple[dict[str, Any], ...]:
        """Return recent article occurrences, newest first.

        One row per (article, source) occurrence so the listing can show where a
        story came from. Ordering is fully deterministic for equal timestamps.
        """
        bounded = max(1, min(int(limit), 500))
        sql = """
            SELECT a.id, a.title, a.canonical_url, a.published_at, a.published_at_source,
                   a.first_seen_at, a.language, a.is_preprint,
                   s.id AS source_id, s.name AS source_name,
                   ac.category_id
            FROM articles a
            JOIN article_occurrences o ON o.article_id = a.id
            JOIN sources s ON s.id = o.source_id
            LEFT JOIN article_categories ac ON ac.article_id = a.id
        """
        parameters: list[object] = []
        if category_id is not None:
            sql += " WHERE ac.category_id = ?"
            parameters.append(category_id)
        sql += " ORDER BY a.first_seen_at DESC, a.id, s.id LIMIT ?"
        parameters.append(bounded)
        rows = self.db.connect().execute(sql, tuple(parameters)).fetchall()
        return tuple(dict(row) for row in rows)

    # -- processing inputs --------------------------------------------------

    def candidate_articles(self, *, since: datetime, limit: int) -> tuple[ArticleRecord, ...]:
        """Articles first seen since ``since``, one row per article.

        When a story has several occurrences, the highest-weight *enabled*
        source wins (ties by source id), so scoring does not depend on insertion
        order. Disabled sources are excluded: a removed feed must stop feeding
        new editions even though its rows stay in the database for history and
        immutable edition snapshots.
        """
        bounded = max(1, min(int(limit), 5000))
        rows = (
            self.db.connect()
            .execute(
                """
            WITH ranked AS (
                SELECT a.id, a.title, a.normalized_title, a.title_hash,
                       a.canonical_url, a.canonical_url_hash, a.original_url,
                       a.description_text, a.image_url, a.revised_at,
                       a.published_at, a.first_seen_at, a.language, a.is_preprint,
                       s.id AS source_id, s.name AS source_name,
                       s.weight AS source_weight, s.categories_json,
                       ROW_NUMBER() OVER (
                           PARTITION BY a.id ORDER BY s.weight DESC, s.id
                       ) AS rn
                FROM articles a
                JOIN article_occurrences o ON o.article_id = a.id
                JOIN sources s ON s.id = o.source_id
                WHERE a.first_seen_at >= ? AND s.enabled = 1
            )
            SELECT * FROM ranked WHERE rn = 1
            ORDER BY first_seen_at DESC, id
            LIMIT ?
            """,
                (format_utc(since), bounded),
            )
            .fetchall()
        )
        articles: list[ArticleRecord] = []
        for row in rows:
            try:
                categories = tuple(str(item) for item in json.loads(row["categories_json"]))
            except (TypeError, ValueError):
                categories = ()
            published_at = (
                parse_utc(row["published_at"])
                if row["published_at"]
                else parse_utc(row["first_seen_at"])
            )
            articles.append(
                ArticleRecord(
                    id=str(row["id"]),
                    title=str(row["title"]),
                    normalized_title=str(row["normalized_title"]),
                    title_hash=str(row["title_hash"]),
                    canonical_url=str(row["canonical_url"]),
                    canonical_url_hash=str(row["canonical_url_hash"]),
                    description_text=row["description_text"],
                    published_at=published_at,
                    first_seen_at=parse_utc(row["first_seen_at"]),
                    language=row["language"],
                    is_preprint=bool(row["is_preprint"]),
                    source_id=str(row["source_id"]),
                    source_name=str(row["source_name"]),
                    source_weight=float(row["source_weight"]),
                    source_categories=categories,
                    original_url=str(row["original_url"]),
                    image_url=row["image_url"],
                    revised_at=parse_utc(row["revised_at"]) if row["revised_at"] else None,
                )
            )
        return tuple(articles)

    def latest_collection_started_at(self) -> datetime | None:
        row = (
            self.db.connect()
            .execute("SELECT started_at FROM collection_runs ORDER BY started_at DESC LIMIT 1")
            .fetchone()
        )
        return parse_utc(row["started_at"]) if row else None

    def suppressed_fingerprints(self, *, since_edition_date: str) -> frozenset[str]:
        rows = (
            self.db.connect()
            .execute(
                "SELECT fingerprint FROM story_history WHERE edition_date >= ?",
                (since_edition_date,),
            )
            .fetchall()
        )
        return frozenset(str(row["fingerprint"]) for row in rows)

    def known_story_fingerprints(self, fingerprints: Sequence[str]) -> frozenset[str]:
        """Return which of ``fingerprints`` have appeared in any retained edition."""
        unique = tuple(dict.fromkeys(fingerprints))
        if not unique:
            return frozenset()
        placeholders = ",".join("?" for _ in unique)
        rows = (
            self.db.connect()
            .execute(
                f"SELECT DISTINCT fingerprint FROM story_history "  # noqa: S608
                f"WHERE fingerprint IN ({placeholders})",
                unique,
            )
            .fetchall()
        )
        return frozenset(str(row["fingerprint"]) for row in rows)

    # -- processing outputs -------------------------------------------------

    def save_classifications(
        self,
        classifications: Sequence[CategoryClassification],
        *,
        config_version: str,
        now: datetime,
    ) -> None:
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            for item in classifications:
                connection.execute(
                    """
                    INSERT INTO article_categories (
                        article_id, category_id, relevance, decision, reason,
                        matched_terms, config_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (article_id, category_id) DO UPDATE SET
                        relevance = excluded.relevance,
                        decision = excluded.decision,
                        reason = excluded.reason,
                        matched_terms = excluded.matched_terms,
                        config_version = excluded.config_version,
                        created_at = excluded.created_at
                    """,
                    (
                        item.article_id,
                        item.category_id,
                        item.relevance,
                        item.decision,
                        item.reason,
                        json.dumps(
                            {
                                "positive": list(item.matched_terms),
                                "negative": list(item.negative_terms),
                            },
                            sort_keys=True,
                        ),
                        config_version,
                        now_text,
                    ),
                )

    def save_scores(
        self,
        scores: Sequence[ArticleScore],
        *,
        config_version: str,
        now: datetime,
    ) -> None:
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            for item in scores:
                connection.execute(
                    """
                    INSERT INTO article_scores (
                        article_id, category_id, relevance, freshness, source_quality,
                        interest, novelty, score, components_json, reasons_json,
                        config_version, computed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (article_id, category_id) DO UPDATE SET
                        relevance = excluded.relevance,
                        freshness = excluded.freshness,
                        source_quality = excluded.source_quality,
                        interest = excluded.interest,
                        novelty = excluded.novelty,
                        score = excluded.score,
                        components_json = excluded.components_json,
                        reasons_json = excluded.reasons_json,
                        config_version = excluded.config_version,
                        computed_at = excluded.computed_at
                    """,
                    (
                        item.article_id,
                        item.category_id,
                        item.components["relevance"],
                        item.components["freshness"],
                        item.components["source_quality"],
                        item.components["interest"],
                        item.components["novelty"],
                        item.score,
                        json.dumps(item.components, sort_keys=True),
                        json.dumps(list(item.reasons)),
                        config_version,
                        now_text,
                    ),
                )

    def replace_clusters(
        self,
        clusters: Sequence[StoryCluster],
        *,
        category_by_cluster: dict[str, str],
        now: datetime,
    ) -> None:
        """Replace the derived cluster tables with the latest processing result."""
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            connection.execute("DELETE FROM story_clusters")
            for cluster in clusters:
                category_id = category_by_cluster.get(cluster.id)
                if category_id is None:
                    continue
                connection.execute(
                    """
                    INSERT INTO story_clusters (
                        id, category_id, representative_article_id, member_count,
                        evidence_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cluster.id,
                        category_id,
                        cluster.representative_article_id,
                        cluster.member_count,
                        json.dumps(
                            [
                                {
                                    "article_id": item.article_id,
                                    "matched_article_id": item.matched_article_id,
                                    "similarity": item.similarity,
                                    "method": item.method,
                                }
                                for item in cluster.evidence
                            ],
                            sort_keys=True,
                        ),
                        now_text,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO cluster_members (
                        cluster_id, article_id, similarity, is_representative
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        cluster.id,
                        cluster.representative_article_id,
                        1.0,
                        1,
                    ),
                )
                for item in cluster.evidence:
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO cluster_members (
                            cluster_id, article_id, similarity, is_representative
                        ) VALUES (?, ?, ?, 0)
                        """,
                        (cluster.id, item.article_id, item.similarity),
                    )

    def explain_article(self, article_id: str) -> dict[str, Any] | None:
        connection = self.db.connect()
        article = connection.execute(
            """
            SELECT id, title, canonical_url, published_at, published_at_source,
                   first_seen_at, language, is_preprint
            FROM articles WHERE id = ?
            """,
            (article_id,),
        ).fetchone()
        if article is None:
            return None
        categories = connection.execute(
            """
            SELECT category_id, relevance, decision, reason, matched_terms
            FROM article_categories WHERE article_id = ?
            ORDER BY category_id
            """,
            (article_id,),
        ).fetchall()
        scores = connection.execute(
            """
            SELECT category_id, relevance, freshness, source_quality, interest,
                   novelty, score, components_json, reasons_json, computed_at
            FROM article_scores WHERE article_id = ?
            ORDER BY category_id
            """,
            (article_id,),
        ).fetchall()
        return {
            "article": dict(article),
            "categories": [dict(row) for row in categories],
            "scores": [dict(row) for row in scores],
        }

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

    def edition_for(self, destination_alias: str, edition_date: str) -> dict[str, Any] | None:
        row = (
            self.db.connect()
            .execute(
                "SELECT * FROM editions WHERE destination_alias = ? AND edition_date = ?",
                (destination_alias, edition_date),
            )
            .fetchone()
        )
        return dict(row) if row else None

    def insert_edition(
        self,
        edition: dict[str, Any],
        *,
        articles: Sequence[dict[str, Any]],
        history: Sequence[dict[str, Any]],
    ) -> bool:
        """Insert an edition and its immutable snapshots. False if it already exists."""
        with self.db.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO editions (
                    id, edition_date, destination, destination_alias, cutoff_at,
                    prepared_at, scheduled_publish_at, published_at, state,
                    story_count, article_count, source_healthy_count,
                    source_failed_count, degraded, config_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edition["id"],
                    edition["edition_date"],
                    edition["destination"],
                    edition["destination_alias"],
                    edition["cutoff_at"],
                    edition["prepared_at"],
                    edition["scheduled_publish_at"],
                    edition.get("published_at"),
                    edition["state"],
                    edition["story_count"],
                    edition["article_count"],
                    edition["source_healthy_count"],
                    edition["source_failed_count"],
                    edition["degraded"],
                    edition["config_version"],
                    edition["created_at"],
                    edition["updated_at"],
                ),
            )
            if cursor.rowcount == 0:
                return False
            for article in articles:
                connection.execute(
                    """
                    INSERT INTO edition_articles (
                        edition_id, article_id, category_id, rank, score,
                        title_snapshot, url_snapshot, source_name_snapshot,
                        published_at_snapshot, excerpt_snapshot, language,
                        is_preprint, alternate_links_json, image_url_snapshot,
                        badge_snapshot
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        edition["id"],
                        article.get("article_id"),
                        article["category_id"],
                        article["rank"],
                        article["score"],
                        article["title_snapshot"],
                        article["url_snapshot"],
                        article["source_name_snapshot"],
                        article.get("published_at_snapshot"),
                        article.get("excerpt_snapshot"),
                        article.get("language"),
                        article["is_preprint"],
                        article.get("alternate_links_json"),
                        article.get("image_url_snapshot"),
                        article.get("badge_snapshot"),
                    ),
                )
            for item in history:
                connection.execute(
                    """
                    INSERT OR REPLACE INTO story_history (
                        fingerprint, article_id, edition_date, category_id, title, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["fingerprint"],
                        item["article_id"],
                        item["edition_date"],
                        item["category_id"],
                        item["title"],
                        item["created_at"],
                    ),
                )
        return True

    def edition_articles(self, edition_id: str) -> tuple[dict[str, Any], ...]:
        rows = (
            self.db.connect()
            .execute(
                """
                SELECT * FROM edition_articles WHERE edition_id = ?
                ORDER BY category_id, rank, id
                """,
                (edition_id,),
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

    def set_edition_state(
        self,
        edition_id: str,
        *,
        state: str,
        now: datetime,
        published_at: datetime | None = None,
    ) -> None:
        with self.db.transaction() as connection:
            connection.execute(
                """
                UPDATE editions SET state = ?, published_at = COALESCE(?, published_at),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    state,
                    format_utc(published_at) if published_at else None,
                    format_utc(now),
                    edition_id,
                ),
            )

    def source_health_counts(self) -> tuple[int, int]:
        """Return ``(healthy, failed)`` for enabled sources."""
        row = (
            self.db.connect()
            .execute(
                """
            SELECT
                SUM(CASE WHEN h.last_success_at IS NOT NULL AND h.consecutive_failures = 0
                         THEN 1 ELSE 0 END) AS healthy,
                SUM(CASE WHEN h.consecutive_failures > 0 THEN 1 ELSE 0 END) AS failed
            FROM sources s
            LEFT JOIN source_health h ON h.source_id = s.id
            WHERE s.enabled = 1
            """
            )
            .fetchone()
        )
        return int(row["healthy"] or 0), int(row["failed"] or 0)

    def insert_outbox(
        self, edition_id: str, messages: Sequence[dict[str, Any]], *, now: datetime
    ) -> tuple[dict[str, Any], ...]:
        """Insert pending messages once; existing rows are never rewritten."""
        now_text = format_utc(now)
        with self.db.transaction() as connection:
            for message in messages:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO delivery_messages (
                        id, edition_id, message_index, kind, category_id, payload_json,
                        payload_hash, state, discord_message_id, attempt_count,
                        next_attempt_at, last_error, created_at, updated_at, sent_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', NULL, 0, NULL, NULL, ?, ?, NULL)
                    """,
                    (
                        message["id"],
                        edition_id,
                        message["message_index"],
                        message["kind"],
                        message.get("category_id"),
                        message["payload_json"],
                        message["payload_hash"],
                        now_text,
                        now_text,
                    ),
                )
        return self.outbox(edition_id)

    def outbox(self, edition_id: str) -> tuple[dict[str, Any], ...]:
        rows = (
            self.db.connect()
            .execute(
                """
                SELECT * FROM delivery_messages WHERE edition_id = ?
                ORDER BY message_index
                """,
                (edition_id,),
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

    def message_by_id(self, message_id: str) -> dict[str, Any] | None:
        row = (
            self.db.connect()
            .execute("SELECT * FROM delivery_messages WHERE id = ?", (message_id,))
            .fetchone()
        )
        return dict(row) if row else None

    def update_message(
        self,
        message_id: str,
        *,
        state: str,
        now: datetime,
        discord_message_id: str | None = None,
        next_attempt_at: datetime | None = None,
        last_error: str | None = None,
        increment_attempts: bool = False,
        sent_at: datetime | None = None,
    ) -> None:
        with self.db.transaction() as connection:
            connection.execute(
                """
                UPDATE delivery_messages SET
                    state = ?,
                    discord_message_id = COALESCE(?, discord_message_id),
                    next_attempt_at = ?,
                    last_error = ?,
                    attempt_count = attempt_count + ?,
                    updated_at = ?,
                    sent_at = COALESCE(?, sent_at)
                WHERE id = ?
                """,
                (
                    state,
                    discord_message_id,
                    format_utc(next_attempt_at) if next_attempt_at else None,
                    last_error,
                    1 if increment_attempts else 0,
                    format_utc(now),
                    format_utc(sent_at) if sent_at else None,
                    message_id,
                ),
            )

    def record_attempt(
        self,
        message_id: str,
        *,
        attempt_number: int,
        outcome: str,
        started_at: datetime,
        finished_at: datetime,
        status_code: int | None = None,
        error_class: str | None = None,
        error_message: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        with self.db.transaction() as connection:
            connection.execute(
                """
                INSERT INTO delivery_attempts (
                    message_id, attempt_number, attempted_at, finished_at, outcome,
                    status_code, error_class, error_message, retry_after_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    attempt_number,
                    format_utc(started_at),
                    format_utc(finished_at),
                    outcome,
                    status_code,
                    error_class,
                    error_message,
                    retry_after_seconds,
                ),
            )

    def editions_in_states(self, states: Sequence[str]) -> tuple[dict[str, Any], ...]:
        if not states:
            return ()
        placeholders = ", ".join("?" for _ in states)
        rows = (
            self.db.connect()
            .execute(
                f"""
                SELECT * FROM editions
                WHERE state IN ({placeholders})
                ORDER BY edition_date, destination_alias
                """,  # noqa: S608 - placeholders are generated, values parameterised
                tuple(states),
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

    def messages_in_states(self, states: Sequence[str]) -> tuple[dict[str, Any], ...]:
        if not states:
            return ()
        placeholders = ", ".join("?" for _ in states)
        rows = (
            self.db.connect()
            .execute(
                f"""
                SELECT * FROM delivery_messages
                WHERE state IN ({placeholders})
                ORDER BY edition_id, message_index
                """,  # noqa: S608 - placeholders are generated, values parameterised
                tuple(states),
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

    def delivery_attempts(self, message_id: str) -> tuple[dict[str, Any], ...]:
        rows = (
            self.db.connect()
            .execute(
                """
                SELECT * FROM delivery_attempts WHERE message_id = ?
                ORDER BY attempt_number, id
                """,
                (message_id,),
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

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

    def confirmed_messages_before(self, cutoff: datetime) -> tuple[dict[str, Any], ...]:
        """Confirmed webhook messages sent before ``cutoff``, oldest first."""
        rows = (
            self.db.connect()
            .execute(
                """
                SELECT id, edition_id, message_index, discord_message_id, sent_at, created_at
                FROM delivery_messages
                WHERE state = 'confirmed' AND discord_message_id IS NOT NULL
                  AND COALESCE(sent_at, created_at) < ?
                ORDER BY COALESCE(sent_at, created_at), edition_id, message_index
                """,
                (format_utc(cutoff),),
            )
            .fetchall()
        )
        return tuple(dict(row) for row in rows)

    # -- retention ----------------------------------------------------------

    def count_articles_seen_before(self, cutoff: datetime) -> int:
        row = (
            self.db.connect()
            .execute(
                "SELECT COUNT(*) AS n FROM articles WHERE last_seen_at < ?",
                (format_utc(cutoff),),
            )
            .fetchone()
        )
        return int(row["n"]) if row else 0

    def prune_articles(self, cutoff: datetime) -> int:
        """Delete raw articles not seen since ``cutoff``.

        Occurrences, classifications, scores and cluster memberships cascade.
        Edition snapshots survive because ``edition_articles.article_id`` is set
        to NULL and the snapshot columns are immutable.
        """
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM articles WHERE last_seen_at < ?",
                (format_utc(cutoff),),
            )
            return cursor.rowcount

    def prune_empty_clusters(self) -> int:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                """
                DELETE FROM story_clusters
                WHERE NOT EXISTS (
                    SELECT 1 FROM cluster_members m WHERE m.cluster_id = story_clusters.id
                )
                """
            )
            return cursor.rowcount

    def count_empty_clusters(self) -> int:
        row = (
            self.db.connect()
            .execute(
                """
                SELECT COUNT(*) AS n FROM story_clusters c
                WHERE NOT EXISTS (
                    SELECT 1 FROM cluster_members m WHERE m.cluster_id = c.id
                )
                """
            )
            .fetchone()
        )
        return int(row["n"]) if row else 0

    def count_editions_before(self, cutoff_date: str) -> int:
        row = (
            self.db.connect()
            .execute(
                "SELECT COUNT(*) AS n FROM editions WHERE edition_date < ?",
                (cutoff_date,),
            )
            .fetchone()
        )
        return int(row["n"]) if row else 0

    def prune_editions(self, cutoff_date: str) -> int:
        """Delete editions older than ``cutoff_date`` (cascades to delivery)."""
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM editions WHERE edition_date < ?",
                (cutoff_date,),
            )
            return cursor.rowcount

    def prune_story_history(self, cutoff_date: str) -> int:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM story_history WHERE edition_date < ?",
                (cutoff_date,),
            )
            return cursor.rowcount

    def count_story_history_before(self, cutoff_date: str) -> int:
        row = (
            self.db.connect()
            .execute(
                "SELECT COUNT(*) AS n FROM story_history WHERE edition_date < ?",
                (cutoff_date,),
            )
            .fetchone()
        )
        return int(row["n"]) if row else 0

    def prune_collection_runs(self, cutoff: datetime) -> int:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM collection_runs WHERE started_at < ?",
                (format_utc(cutoff),),
            )
            return cursor.rowcount

    def count_collection_runs_before(self, cutoff: datetime) -> int:
        row = (
            self.db.connect()
            .execute(
                "SELECT COUNT(*) AS n FROM collection_runs WHERE started_at < ?",
                (format_utc(cutoff),),
            )
            .fetchone()
        )
        return int(row["n"]) if row else 0

    # -- summary ------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        return {
            "counts": self.db.table_counts(),
            "database_size_bytes": self.db.database_size_bytes(),
            "schema_version": self.db.schema_version(),
            "delivery_states": self.delivery_state_counts(),
            "latest_edition": self.latest_edition(),
            "recent_runs": [run.__dict__ for run in self.recent_runs(5)],
            "state": self.db.state_snapshot(),
        }


def connect_readonly(database_path: str | Path, *, busy_timeout_ms: int = 2000) -> Database:
    return Database(database_path, busy_timeout_ms=busy_timeout_ms, read_only=True)


__all__ = [
    "CollectionRunSummary",
    "PersistResult",
    "Repository",
    "SourceHealth",
    "connect_readonly",
]
