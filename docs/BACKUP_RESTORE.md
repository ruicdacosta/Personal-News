# Backup and restore

The database is SQLite in WAL mode. Never copy it with `cp` while the service is
running; use the online backup command, which uses SQLite's backup API and
produces a consistent snapshot.

## What is backed up

`backup` writes the whole database, including:

- sources and health, articles and occurrences;
- classifications, scores and derived clusters;
- collection runs and story history;
- immutable editions, story snapshots and delivery state;
- operational state and schema migrations.

Backups are written to `storage.backup_dir` (default `/app/data/backups`) as
`news-YYYYMMDDTHHMMSSZ.sqlite3` in UTC. Each snapshot is verified with
`PRAGMA integrity_check` and a schema-version check before it is reported.

## Take a backup

```bash
docker compose exec daily-intelligence backup
```

or, from the host without a running service:

```bash
docker compose run --rm daily-intelligence backup
```

JSON output for automation:

```bash
docker compose exec daily-intelligence backup --json
```

Retention keeps the newest `storage.backup_retention` files (default 7). Older
files are deleted after the new snapshot is verified.

## Verify a backup

`backup` already verifies the file. To verify an existing snapshot, point
`restore` at it without `--confirm`; it validates first and then refuses:

```bash
docker compose run --rm daily-intelligence restore /app/data/backups/news-20261127T033000Z.sqlite3
```

A valid file produces the confirmation refusal with exit code 3. An invalid file
produces a storage error before any change.

You can also inspect it with Python inside the container:

```bash
docker compose run --rm --entrypoint python daily-intelligence -c \
  "import sqlite3; print(sqlite3.connect('/app/data/backups/news-20261127T033000Z.sqlite3').execute('PRAGMA integrity_check').fetchone()[0])"
```

## Restore

Restore replaces the live database and applies any newer migrations. It refuses
the live database as its source and requires `--confirm`.

```bash
docker compose stop daily-intelligence
docker compose run --rm daily-intelligence backup
docker compose run --rm daily-intelligence restore /app/data/backups/news-20261127T033000Z.sqlite3 --confirm
docker compose start daily-intelligence
docker compose exec daily-intelligence healthcheck
```

The pre-restore backup is deliberate: it preserves the current state if the
snapshot turns out to be older than expected.

`restore` reports the schema version before and after, plus any migrations
applied. A restore does not resend confirmed deliveries; it restores the outbox
and delivery states exactly as they were.

## Offsite copies

The Compose volume is local. To keep an offsite copy, copy a *verified snapshot*
file, not the live database:

```bash
docker compose exec daily-intelligence backup
docker cp daily-intelligence:/app/data/backups/news-20261127T033000Z.sqlite3 ./news-backup.sqlite3
```

Encrypt backups if they leave the host. They contain article history and delivery
metadata, not webhook secrets.

## Disaster recovery

1. Install the repository and image on the new host.
2. Create `.env` with the webhook secrets (or leave publication disabled).
3. Start the service once so the data volume and migrations exist.
4. Stop it.
5. Restore the latest verified snapshot.
6. Start it and run `healthcheck`.
7. Preview the current date before arming publication.

```bash
docker compose up -d
docker compose stop daily-intelligence
docker compose run --rm daily-intelligence restore /app/data/backups/news-YYYYMMDDTHHMMSSZ.sqlite3 --confirm
docker compose start daily-intelligence
docker compose exec daily-intelligence healthcheck
```

## Retention interaction

`cleanup` removes raw articles older than `storage.article_retention_days`
(default 90), plus old story history, collection runs and empty clusters.
Edition snapshots and delivery history survive indefinitely unless
`storage.edition_retention_days` is set explicitly. Backups are independent of
`cleanup`; they are rotated only by `backup`.

## What not to do

- Do not copy `news.sqlite3` while the service is running.
- Do not copy only the main file and ignore `-wal`/`-shm`.
- Do not restore over a running service.
- Do not delete a `sending` delivery row to "fix" ambiguity; reconcile it.
- Do not store `.env` in the same offsite bucket as the database.
