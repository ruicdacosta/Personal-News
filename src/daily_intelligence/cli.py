"""Command line interface.

Commands are added here as their phase lands, so `--help` never advertises
behaviour that does not exist yet. Exit codes are stable:

0 success, 1 runtime failure, 2 configuration error, 3 operator refusal,
4 unhealthy state, 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import shutil
import signal
import sqlite3
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from daily_intelligence import __version__
from daily_intelligence.collectors.feed import parse_feed
from daily_intelligence.collectors.http import FetchPolicy, HttpFetcher
from daily_intelligence.collectors.service import CollectionService
from daily_intelligence.configuration import (
    Configuration,
    SourceConfig,
    load_config,
    resolve_secrets,
)
from daily_intelligence.database.db import Database, discover_migrations
from daily_intelligence.database.repository import Repository
from daily_intelligence.errors import (
    ConfigurationError,
    DailyIntelligenceError,
    FetchError,
    HealthCheckError,
    OperatorError,
    ParseError,
    StorageError,
)
from daily_intelligence.logging_setup import configure_logging
from daily_intelligence.utils.clock import SystemClock
from daily_intelligence.utils.netguard import validate_url
from daily_intelligence.utils.timeutil import format_utc, parse_utc

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2
EXIT_OPERATOR = 3
EXIT_UNHEALTHY = 4
EXIT_INTERRUPTED = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="daily-intelligence",
        description="Deterministic RSS/Atom news digest published to Discord.",
    )
    parser.add_argument("--version", action="version", version=f"Daily Intelligence {__version__}")
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="directory containing settings.yaml, feeds.yaml, categories.yaml, "
        "interests.yaml and ranking.yaml (default: $DI_CONFIG_DIR or ./config)",
    )
    parser.add_argument("--log-level", default=None, help="override the configured log level")
    parser.add_argument("--log-format", choices=("json", "text"), default=None)
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    validate = subparsers.add_parser("validate-config", help="validate configuration and secrets")
    validate.add_argument("--json", action="store_true", help="machine-readable output")

    stats = subparsers.add_parser("stats", help="show database and delivery statistics")
    stats.add_argument("--json", action="store_true", help="machine-readable output")

    health = subparsers.add_parser("healthcheck", help="cheap local health check")
    health.add_argument("--json", action="store_true", help="machine-readable output")

    collect = subparsers.add_parser("collect", help="fetch every enabled feed once")
    collect.add_argument("--json", action="store_true", help="machine-readable output")
    collect.add_argument(
        "--trigger",
        default="manual",
        help="label stored with the run (default: manual)",
    )

    feeds = subparsers.add_parser(
        "validate-feeds",
        help="check configured feeds; no network unless --live is given",
    )
    feeds.add_argument(
        "--live",
        action="store_true",
        help="actually request every enabled feed (manual verification only)",
    )
    feeds.add_argument("--json", action="store_true", help="machine-readable output")

    listing = subparsers.add_parser("list-articles", help="list stored articles")
    listing.add_argument("--category", default=None, help="restrict to one category id")
    listing.add_argument("--limit", type=int, default=20, help="maximum rows (default: 20)")
    listing.add_argument("--json", action="store_true", help="machine-readable output")

    explain = subparsers.add_parser(
        "explain-score", help="show stored classification and score for one article"
    )
    explain.add_argument("article_id", help="article id from list-articles")
    explain.add_argument("--json", action="store_true", help="machine-readable output")

    subparsers.add_parser("run", help="run the scheduler until SIGTERM")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_OK

    try:
        config = load_config(args.config_dir)
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    configure_logging(
        level=args.log_level or config.settings.logging.level,
        fmt=args.log_format or config.settings.logging.format,
        version=__version__,
    )

    handlers = {
        "validate-config": _cmd_validate_config,
        "stats": _cmd_stats,
        "healthcheck": _cmd_healthcheck,
        "collect": _cmd_collect,
        "validate-feeds": _cmd_validate_feeds,
        "list-articles": _cmd_list_articles,
        "explain-score": _cmd_explain_score,
        "run": _cmd_run,
    }
    handler = handlers[args.command]
    try:
        return handler(args, config)
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except HealthCheckError as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return EXIT_UNHEALTHY
    except OperatorError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_OPERATOR
    except DailyIntelligenceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _database_path(config: Configuration) -> Path:
    return Path(config.settings.storage.database_path).expanduser()


def _open_database(config: Configuration, *, migrate: bool = False) -> Database:
    database = Database(
        _database_path(config),
        busy_timeout_ms=config.settings.storage.busy_timeout_ms,
    )
    database.connect()
    if migrate:
        database.migrate()
    return database


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _fetch_policy(config: Configuration) -> FetchPolicy:
    collection = config.settings.collection
    return FetchPolicy(
        allow_http=collection.allow_http,
        connect_timeout_seconds=collection.connect_timeout_seconds,
        request_timeout_seconds=collection.request_timeout_seconds,
        max_response_bytes=collection.max_response_bytes,
        max_redirects=collection.max_redirects,
        max_retries=collection.max_retries,
        retry_base_seconds=collection.retry_base_seconds,
        max_retry_after_seconds=collection.max_retry_after_seconds,
        user_agent=collection.user_agent,
    )


def _require_existing_database(config: Configuration) -> Path:
    path = _database_path(config)
    if not path.exists():
        raise StorageError(
            f"database does not exist at {path}; run 'collect' or start the service first"
        )
    return path


def _heartbeat_age_seconds(database: Database) -> float | None:
    try:
        raw = database.get_state("scheduler.heartbeat")
    except sqlite3.Error:
        return None
    if not raw:
        return None
    try:
        beat = parse_utc(raw)
    except ValueError:
        return None
    return (SystemClock().now() - beat).total_seconds()


# ---------------------------------------------------------------------------
# validate-config
# ---------------------------------------------------------------------------


def _cmd_validate_config(args: argparse.Namespace, config: Configuration) -> int:
    secrets = resolve_secrets(config)
    enabled_sources = config.enabled_sources()
    enabled_categories = config.enabled_categories()
    per_category = {
        category.id: len(config.sources_for_category(category.id))
        for category in enabled_categories
    }
    empty_categories = [category_id for category_id, count in per_category.items() if count == 0]
    payload: dict[str, Any] = {
        "status": "ok",
        "config_dir": str(config.config_dir),
        "config_version": config.version,
        "timezone": config.settings.app.timezone,
        "language": config.settings.app.language,
        "sources": {
            "total": len(config.sources),
            "enabled": len(enabled_sources),
            "disabled": len(config.sources) - len(enabled_sources),
            "per_category": per_category,
        },
        "categories": {
            "total": len(config.categories),
            "enabled": len(enabled_categories),
            "empty": empty_categories,
        },
        "interests": len(config.interests.interests),
        "exclusions": len(config.interests.exclusions),
        "publication": {
            "enabled": config.settings.publication.enabled,
            "destination": config.settings.publication.destination,
            "destination_alias": config.settings.publication.destination_alias,
            "max_articles_per_category": config.settings.publication.max_articles_per_category,
            "max_daily_articles": config.settings.publication.max_daily_articles,
        },
        "secrets": {
            "production_webhook": secrets.has_production,
            "test_webhook": secrets.has_test,
        },
        "warnings": [],
    }
    if empty_categories:
        payload["warnings"].append(
            "categories with no enabled source: " + ", ".join(empty_categories)
        )
    if config.settings.publication.enabled and not secrets.has_production:
        raise ConfigurationError(
            "publication is enabled but no production webhook is configured; set "
            f"{config.settings.publication.discord.webhook_env} or a mounted secret file"
        )

    if args.json:
        _print_json(payload)
    else:
        print(f"Configuration OK  (version {config.version})")
        print(f"  directory : {config.config_dir}")
        print(f"  timezone  : {config.settings.app.timezone}")
        print(
            f"  sources   : {payload['sources']['enabled']} enabled / "
            f"{payload['sources']['total']} configured"
        )
        print(
            f"  categories: {payload['categories']['enabled']} enabled / "
            f"{payload['categories']['total']} configured"
        )
        print(
            "  publication: "
            + ("ARMED" if config.settings.publication.enabled else "disabled (safe)")
            + (", production webhook present" if secrets.has_production else ", no webhook")
        )
        for warning in payload["warnings"]:
            print(f"  warning   : {warning}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------


def _cmd_stats(args: argparse.Namespace, config: Configuration) -> int:
    database = _open_database(config)
    try:
        database.assert_current()
        repository = Repository(database)
        summary = repository.summary()
        data_dir = _database_path(config).parent
        usage = shutil.disk_usage(data_dir if data_dir.exists() else Path.cwd())
        summary["disk"] = {
            "total_bytes": usage.total,
            "free_bytes": usage.free,
            "used_percent": round(100 * usage.used / usage.total, 1) if usage.total else 0.0,
        }
    finally:
        database.close()

    if args.json:
        _print_json(summary)
        return EXIT_OK

    print("Daily Intelligence statistics")
    print(f"  schema version : {summary['schema_version']}")
    print(f"  database       : {summary['counts']}")
    print(f"  database bytes : {summary['database_size_bytes']}")
    print(f"  delivery       : {summary['delivery_states'] or 'no messages'}")
    latest = summary["latest_edition"]
    if latest:
        print(
            f"  latest edition : {latest['edition_date']} "
            f"state={latest['state']} stories={latest['story_count']}"
        )
    else:
        print("  latest edition : none")
    for run in summary["recent_runs"]:
        print(
            f"  run {run['started_at']} {run['trigger']:<9} {run['outcome']:<10} "
            f"new={run['articles_new']} updated={run['articles_updated']} "
            f"failed={run['sources_failed']}"
        )
    print(f"  disk free      : {summary['disk']['free_bytes']} bytes")
    return EXIT_OK


# ---------------------------------------------------------------------------
# healthcheck
# ---------------------------------------------------------------------------


def _cmd_healthcheck(args: argparse.Namespace, config: Configuration) -> int:
    path = _database_path(config)
    checks: dict[str, Any] = {}
    problems: list[str] = []
    degraded: list[str] = []

    checks["database_path"] = str(path)
    if not path.exists():
        problems.append(f"database does not exist at {path}")
        payload = {"status": "unhealthy", "checks": checks, "problems": problems}
        if args.json:
            _print_json(payload)
        raise HealthCheckError("; ".join(problems))

    database = Database(
        path,
        busy_timeout_ms=config.settings.storage.busy_timeout_ms,
        read_only=True,
    )
    try:
        database.connect()
        version = database.schema_version()
        latest = max(migration.version for migration in discover_migrations())
        checks["schema_version"] = version
        if version != latest:
            problems.append(f"schema version {version} != expected {latest}")

        counts = database.table_counts()
        checks["articles"] = counts.get("articles", 0)
        checks["editions"] = counts.get("editions", 0)

        heartbeat_age = _heartbeat_age_seconds(database)
        checks["heartbeat_age_seconds"] = None if heartbeat_age is None else round(heartbeat_age)
        interval = config.settings.scheduler.collection_interval_minutes * 60
        if heartbeat_age is None:
            degraded.append("no scheduler heartbeat recorded yet")
        elif heartbeat_age > max(2 * interval, 900):
            problems.append(
                f"scheduler heartbeat is {int(heartbeat_age)}s old "
                f"(expected under {max(2 * interval, 900)}s)"
            )

        try:
            ambiguous = (
                database.connect()
                .execute(
                    "SELECT COUNT(*) AS n FROM delivery_messages "
                    "WHERE state IN ('ambiguous', 'sending')"
                )
                .fetchone()
            )
            ambiguous_count: int | None = int(ambiguous["n"]) if ambiguous else 0
        except sqlite3.Error:
            ambiguous_count = None
        checks["ambiguous_messages"] = ambiguous_count
        if ambiguous_count:
            degraded.append(f"{ambiguous_count} delivery message(s) need reconciliation")

        usage = shutil.disk_usage(path.parent)
        checks["disk_free_bytes"] = usage.free
        if usage.free < 512 * 1024 * 1024:
            problems.append("less than 512 MiB free on the data volume")
    finally:
        database.close()

    status = "unhealthy" if problems else ("degraded" if degraded else "ok")
    payload = {"status": status, "checks": checks, "problems": problems, "degraded": degraded}
    if args.json:
        _print_json(payload)
    else:
        print(f"status: {status}")
        for key, value in checks.items():
            print(f"  {key}: {value}")
        for problem in problems:
            print(f"  problem: {problem}")
        for note in degraded:
            print(f"  degraded: {note}")
    if problems:
        raise HealthCheckError("; ".join(problems))
    return EXIT_OK


# ---------------------------------------------------------------------------
# collect
# ---------------------------------------------------------------------------


def _cmd_collect(args: argparse.Namespace, config: Configuration) -> int:
    database = _open_database(config, migrate=True)
    try:
        repository = Repository(database)
        with HttpFetcher(_fetch_policy(config)) as fetcher:
            report = CollectionService(config, repository, fetcher).collect(trigger=args.trigger)
    finally:
        database.close()

    payload = report.to_dict()
    if args.json:
        _print_json(payload)
    else:
        print(
            f"Collection {report.outcome}: {report.sources_succeeded} succeeded, "
            f"{report.sources_unchanged} unchanged, {report.sources_failed} failed"
        )
        print(
            f"  entries seen   : {report.entries_seen}\n"
            f"  articles new   : {report.articles_new}\n"
            f"  articles updated: {report.articles_updated}\n"
            f"  run id         : {report.run_id}"
        )
        for outcome in report.outcomes:
            if outcome.status == "failed":
                print(f"  failed {outcome.source_id}: {outcome.error}")

    if report.sources_attempted and not (report.sources_succeeded or report.sources_unchanged):
        return EXIT_FAILURE
    return EXIT_OK


# ---------------------------------------------------------------------------
# validate-feeds
# ---------------------------------------------------------------------------


def _cmd_validate_feeds(args: argparse.Namespace, config: Configuration) -> int:
    sources = config.enabled_sources()
    invalid: list[dict[str, Any]] = []
    for source in sources:
        try:
            validate_url(source.url, allow_http=config.settings.collection.allow_http)
        except DailyIntelligenceError as exc:
            invalid.append({"source_id": source.id, "url": source.url, "error": str(exc)})

    payload: dict[str, Any] = {
        "mode": "live" if args.live else "offline",
        "sources": len(sources),
        "invalid_urls": invalid,
        "results": [],
    }

    if args.live:
        policy = _fetch_policy(config)
        with HttpFetcher(policy) as fetcher:

            def _probe(source: SourceConfig) -> dict[str, Any]:
                try:
                    result = fetcher.fetch(source.url)
                    entries = 0
                    if not result.not_modified:
                        entries = len(
                            parse_feed(
                                result.content or b"",
                                max_entries=config.settings.collection.max_entries_per_feed,
                            ).entries
                        )
                    return {
                        "source_id": source.id,
                        "name": source.name,
                        "status": "ok",
                        "http_status": result.status_code,
                        "entries": entries,
                        "error": None,
                    }
                except (FetchError, ParseError) as exc:
                    return {
                        "source_id": source.id,
                        "name": source.name,
                        "status": "failed",
                        "http_status": getattr(exc, "status_code", None),
                        "entries": 0,
                        "error": str(exc),
                    }

            with ThreadPoolExecutor(
                max_workers=min(config.settings.collection.max_workers, len(sources) or 1),
                thread_name_prefix="validate",
            ) as pool:
                futures = {pool.submit(_probe, source): source for source in sources}
                for future in as_completed(futures):
                    payload["results"].append(future.result())
            payload["results"].sort(key=lambda item: item["source_id"])

    if args.json:
        _print_json(payload)
    else:
        print(f"Feed validation ({payload['mode']}): {len(sources)} enabled source(s)")
        if not args.live:
            for source in sources:
                verification = source.verification
                checked = verification.checked_at or "never"
                print(
                    f"  {source.id:<28} {verification.status:<10} "
                    f"checked={checked} entries={verification.entry_count}"
                )
        else:
            for result in payload["results"]:
                marker = "ok  " if result["status"] == "ok" else "FAIL"
                print(
                    f"  {marker} {result['source_id']:<28} "
                    f"http={result['http_status']} entries={result['entries']}"
                    + (f" error={result['error']}" if result["error"] else "")
                )
        for item in invalid:
            print(f"  INVALID URL {item['source_id']}: {item['error']}")

    failures = [item for item in payload["results"] if item["status"] != "ok"]
    if invalid or failures:
        return EXIT_FAILURE
    return EXIT_OK


# ---------------------------------------------------------------------------
# list-articles
# ---------------------------------------------------------------------------


def _cmd_list_articles(args: argparse.Namespace, config: Configuration) -> int:
    _require_existing_database(config)
    database = _open_database(config)
    try:
        database.assert_current()
        rows = Repository(database).list_articles(category_id=args.category, limit=args.limit)
    finally:
        database.close()

    if args.json:
        _print_json({"count": len(rows), "articles": list(rows)})
        return EXIT_OK

    if not rows:
        print("No stored articles.")
        return EXIT_OK

    print(f"{len(rows)} stored article occurrence(s)")
    for row in rows:
        published = row["published_at"] or "unknown"
        print(
            f"  [{row['category_id'] or '-'}] {row['title']}\n"
            f"      {row['source_name']} | {published} | {row['canonical_url']}"
        )
    return EXIT_OK


# ---------------------------------------------------------------------------
# explain-score
# ---------------------------------------------------------------------------


def _cmd_explain_score(args: argparse.Namespace, config: Configuration) -> int:
    _require_existing_database(config)
    database = _open_database(config)
    try:
        database.assert_current()
        explanation = Repository(database).explain_article(args.article_id)
    finally:
        database.close()

    if explanation is None:
        raise DailyIntelligenceError(f"article not found: {args.article_id}")

    if args.json:
        _print_json(explanation)
        return EXIT_OK

    article = explanation["article"]
    print(f"{article['title']}\n  {article['canonical_url']}")
    print(
        f"  published {article['published_at'] or 'unknown'} "
        f"({article['published_at_source']}), first seen {article['first_seen_at']}"
    )
    if not explanation["categories"]:
        print("  no classification stored; run processing first")
        return EXIT_OK
    print("  classifications:")
    for row in explanation["categories"]:
        detail = f"reason={row['reason']}" if row["reason"] else ""
        print(
            f"    {row['category_id']:<14} {row['decision']:<9} "
            f"relevance={row['relevance']:.4f} {detail}".rstrip()
        )
    if explanation["scores"]:
        print("  scores:")
        for row in explanation["scores"]:
            print(
                f"    {row['category_id']:<14} score={row['score']:.2f} "
                f"(R={row['relevance']:.3f} F={row['freshness']:.3f} "
                f"Q={row['source_quality']:.3f} P={row['interest']:.3f} "
                f"D={row['novelty']:.3f})"
            )
    return EXIT_OK


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _cmd_run(args: argparse.Namespace, config: Configuration) -> int:
    """Supervise the application.

    Phase 1 provides the validated, migrated, heartbeat-emitting shell; the
    scheduler replaces the idle loop in a later phase.
    """
    database = _open_database(config, migrate=True)
    repository = Repository(database)
    repository.sync_sources(config.sources)
    stop = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        print(f"received signal {signum}, shutting down", file=sys.stderr)
        stop.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    print(
        f"Daily Intelligence {__version__} starting "
        f"(config {config.version}, database {_database_path(config)})"
    )
    database.set_state("scheduler.heartbeat", format_utc(SystemClock().now()))
    database.set_state("scheduler.started_at", format_utc(SystemClock().now()))
    try:
        while not stop.wait(5.0):
            database.set_state("scheduler.heartbeat", format_utc(SystemClock().now()))
    finally:
        database.set_state("scheduler.stopped_at", format_utc(SystemClock().now()))
        database.close()
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
