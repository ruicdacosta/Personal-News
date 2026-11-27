"""SQLite access: connections, pragmas, transactions and migrations.

One connection per process, WAL journaling, foreign keys enforced, explicit
transaction boundaries. HTTP work never happens inside a transaction.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from daily_intelligence.errors import StorageError
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import format_utc

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


def discover_migrations(directory: Path | None = None) -> tuple[Migration, ...]:
    """Return migrations ordered by numeric prefix, verifying their filenames."""
    base = directory or MIGRATIONS_DIR
    migrations: list[Migration] = []
    for path in sorted(base.glob("*.sql")):
        prefix, _, remainder = path.stem.partition("_")
        if not prefix.isdigit():
            raise StorageError(f"migration {path.name} does not start with a numeric version")
        sql = path.read_text(encoding="utf-8")
        migrations.append(
            Migration(
                version=int(prefix),
                name=remainder or path.stem,
                sql=sql,
                checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            )
        )
    if not migrations:
        raise StorageError(f"no migrations found in {base}")
    versions = [migration.version for migration in migrations]
    if len(set(versions)) != len(versions):
        raise StorageError("duplicate migration versions")
    return tuple(migrations)


def split_statements(sql: str) -> list[str]:
    """Split a SQL script into complete statements, ignoring comments.

    ``sqlite3.executescript`` implicitly commits before running, which would
    break transactional migrations, so statements are executed individually.
    """
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines(keepends=True):
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        buffer.append(line)
        candidate = "".join(buffer)
        if sqlite3.complete_statement(candidate):
            statements.append(candidate.strip())
            buffer = []
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


class Database:
    """Owns a single SQLite connection for the lifetime of the process."""

    def __init__(
        self,
        path: Path | str,
        *,
        busy_timeout_ms: int = 5000,
        clock: Clock | None = None,
        read_only: bool = False,
    ) -> None:
        self.path = Path(path)
        self.busy_timeout_ms = busy_timeout_ms
        self.clock: Clock = clock or SystemClock()
        self.read_only = read_only
        self._connection: sqlite3.Connection | None = None

    # -- connection ---------------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.read_only:
                uri = f"file:{self.path}?mode=ro"
                connection = sqlite3.connect(uri, uri=True, timeout=self.busy_timeout_ms / 1000)
            else:
                connection = sqlite3.connect(str(self.path), timeout=self.busy_timeout_ms / 1000)
        except sqlite3.Error as exc:
            raise StorageError(f"cannot open database {self.path}: {exc}") from exc
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        # PRAGMA statements cannot be parameterised; the value is an int.
        connection.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
        if not self.read_only and str(self.path) != ":memory:":
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = NORMAL")
            except sqlite3.Error as exc:
                raise StorageError(f"cannot enable WAL on {self.path}: {exc}") from exc
        self._connection = connection
        return connection

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- transactions -------------------------------------------------------

    @contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        if connection.in_transaction:
            raise StorageError("nested transactions are not supported")
        connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()

    # -- migrations ---------------------------------------------------------

    def applied_migrations(self) -> dict[int, str]:
        connection = self.connect()
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if not exists:
            if self.read_only:
                return {}
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version    INTEGER PRIMARY KEY,
                    name       TEXT NOT NULL,
                    checksum   TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )
            return {}
        rows = connection.execute("SELECT version, checksum FROM schema_migrations").fetchall()
        return {int(row["version"]): str(row["checksum"]) for row in rows}

    def migrate(self) -> tuple[int, ...]:
        """Apply outstanding migrations transactionally. Returns applied versions."""
        applied = self.applied_migrations()
        pending = [m for m in discover_migrations() if m.version not in applied]
        for migration in discover_migrations():
            if migration.version in applied and applied[migration.version] != migration.checksum:
                raise StorageError(
                    f"migration {migration.version:04d}_{migration.name} was modified after being "
                    "applied; add a new migration instead of editing history"
                )
        applied_now: list[int] = []
        for migration in pending:
            statements = split_statements(migration.sql)
            with self.transaction() as connection:
                for statement in statements:
                    try:
                        connection.execute(statement)
                    except sqlite3.Error as exc:
                        raise StorageError(
                            f"migration {migration.version:04d}_{migration.name} failed: {exc}"
                        ) from exc
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        migration.version,
                        migration.name,
                        migration.checksum,
                        format_utc(self.clock.now()),
                    ),
                )
            applied_now.append(migration.version)
        return tuple(applied_now)

    def schema_version(self) -> int:
        applied = self.applied_migrations()
        return max(applied) if applied else 0

    def assert_current(self) -> None:
        latest = max(migration.version for migration in discover_migrations())
        current = self.schema_version()
        if current != latest:
            raise StorageError(
                f"database schema is at version {current}, expected {latest}; "
                "run the application once to apply migrations"
            )

    # -- maintenance --------------------------------------------------------

    def integrity_check(self) -> str:
        row = self.connect().execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"

    def backup_to(self, target: Path) -> Path:
        """Consistent online snapshot using SQLite's backup API."""
        target.parent.mkdir(parents=True, exist_ok=True)
        source = self.connect()
        destination = sqlite3.connect(str(target))
        try:
            source.backup(destination)
            destination.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"backup to {target} failed: {exc}") from exc
        finally:
            destination.close()
        return target

    def restore_from(self, source: Path) -> None:
        """Replace this database's contents from a backup using the SQLite API.

        Using SQLite's own backup API avoids copying a live WAL database file and
        leaves the destination in a consistent state even if the backup is on a
        different filesystem.
        """
        if self.read_only:
            raise StorageError("cannot restore into a read-only database")
        backup = Path(source).expanduser()
        if not backup.exists():
            raise StorageError(f"backup does not exist: {backup}")
        if backup.resolve() == self.path.resolve():
            raise StorageError("refusing to restore a database from itself")
        try:
            source_connection = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            raise StorageError(f"cannot open backup {backup}: {exc}") from exc
        destination = self.connect()
        try:
            source_connection.backup(destination)
            destination.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"restore from {backup} failed: {exc}") from exc
        finally:
            source_connection.close()

    def table_counts(self) -> dict[str, int]:
        connection = self.connect()
        tables = [
            "sources",
            "articles",
            "article_occurrences",
            "editions",
            "edition_articles",
            "delivery_messages",
            "collection_runs",
            "story_history",
        ]
        counts: dict[str, int] = {}
        for table in tables:
            try:
                row = connection.execute(
                    f"SELECT COUNT(*) AS n FROM {table}"  # noqa: S608 - table name from a fixed list
                ).fetchone()
            except sqlite3.Error:
                continue
            counts[table] = int(row["n"]) if row else 0
        return counts

    def database_size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self.path}{suffix}")
            if candidate.exists():
                total += candidate.stat().st_size
        return total

    # -- operational state --------------------------------------------------

    def get_state(self, key: str) -> str | None:
        row = (
            self.connect()
            .execute("SELECT value FROM operational_state WHERE key = ?", (key,))
            .fetchone()
        )
        return str(row["value"]) if row else None

    def set_state(self, key: str, value: str) -> None:
        now = format_utc(self.clock.now())
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO operational_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                                               updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def state_snapshot(self) -> dict[str, str]:
        rows = self.connect().execute("SELECT key, value FROM operational_state").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Cursor]:
        cursor = self.connect().cursor()
        try:
            yield cursor
        finally:
            cursor.close()
