# Operations

How the running service collects, freezes, publishes, retries, prunes and
recovers. The scheduler is the only long-running process; every other command is
a short-lived operator action against the same SQLite database.

## Process lifecycle

```bash
daily-intelligence --config-dir /app/config run
```

`run` performs startup reconciliation before it arms the scheduler:

1. migrate the database and sync the configured sources;
2. mark any interrupted Discord send as `ambiguous` (never resent automatically);
3. mark prepared editions whose local recovery deadline has passed as `missed`;
4. run one catch-up collection if the newest collection run is older than
   `scheduler.startup_catchup_max_age_minutes`;
5. if publication is armed and today's edition is due, prepare and publish it;
6. register the wall-clock jobs and block until `SIGTERM` or `SIGINT`.

Startup is idempotent: a second start does not repeat a recent catch-up, does not
resend a confirmed edition, and does not publish an edition already marked
`published`.

### Schedule

All times in `config/settings.yaml` are Lisbon wall-clock times. They are
resolved through `zoneinfo`, not fixed UTC offsets, so the container may run in
UTC.

| Job | Default | Meaning |
| --- | --- | --- |
| collection | every 180 min from 00:00, plus 06:45 | fetch and persist feeds |
| preparation | 06:55 | freeze today's edition and outbox |
| publication | 07:00 | deliver the prepared edition |
| deadline | 12:00 | mark still-unpublished editions `missed` |
| heartbeat | every 60 s | update `scheduler.heartbeat` |
| maintenance | 03:30 | retention cleanup and backup |
| discord-cleanup | 07:05 | delete this webhook's digest messages older than retention (after publication) |

`collection_mode: wall_clock` requires `collection_interval_minutes` to divide
1440. Use `collection_mode: elapsed` with an `IntervalTrigger` for intervals that
do not align to local midnight. On the spring transition a nonexistent local time
is shifted forward by the tz database; on the autumn transition the first
occurrence wins (`fold=0`) and duplicate instants are removed.

### Armed-only publication

Scheduled preparation and publication are skipped unless **both**:

- `publication.enabled: true` in configuration, and
- a production webhook resolves from the environment or a mounted secret file.

An unarmed installation never freezes an edition, writes delivery history or
sends anything. Manual `preview` still renders locally and may refresh derived
processing state, but it never writes editions, history or outbox rows.

## Locks

Each workflow takes a short-lived advisory lock:

| Operation | Lock file | Used by |
| --- | --- | --- |
| collection | `<database_dir>/locks/collection.lock` | `collect`, scheduled collection |
| preparation | `<database_dir>/locks/preparation.lock` | `preview`, scheduled prepare |
| publication | `<database_dir>/locks/publication.lock` | `publish`, scheduled publish, deadline check |
| maintenance | `<database_dir>/locks/maintenance.lock` | `backup`, `cleanup`, `cleanup-messages`, `restore`, scheduled maintenance and discord-cleanup |

Locks are acquired for the duration of one operation, not for the scheduler's
lifetime, so an operator can run `backup` between jobs. A second operation waits
up to `storage.lock_timeout_seconds` (default 30) and then exits with a lock
error. Scheduled jobs log and skip instead of crashing the process.

## Retention

`cleanup` prunes raw data that is no longer needed for rendering or explanation:

- articles whose `last_seen_at` is older than `storage.article_retention_days`
  (default 90);
- story-history rows older than the same window;
- collection runs older than the same window;
- clusters left with no members.

Edition snapshots, edition-article rows and delivery history are **kept
indefinitely** by default. Set `storage.edition_retention_days` only if you
accept losing old editions; when set, old editions, their snapshots and their
delivery rows are pruned together.

```bash
daily-intelligence cleanup --dry-run   # report counts, delete nothing
daily-intelligence cleanup             # apply retention
daily-intelligence cleanup --json
```

Webhook messages are a separate concern: `cleanup-messages` deletes only this
webhook's own confirmed digest messages older than
`publication.discord.message_retention_days` (shipped value 1), leaving the local
delivery rows as `deleted`. It runs daily at `scheduler.discord_cleanup_time`
(07:05, just after publication) and accepts `--dry-run` or `--confirm`. See
`docs/DELIVERY.md`.

## Backup and restore

Backups use SQLite's online backup API, so they are consistent even while the
service is running (WAL included). A backup is written to
`storage.backup_dir/news-YYYYMMDDTHHMMSSZ.sqlite3`, verified with
`PRAGMA integrity_check` and a schema-version check, and then old files are
pruned to `storage.backup_retention` (default 7).

```bash
daily-intelligence backup
daily-intelligence backup --json
```

Restore replaces the live database. It requires `--confirm`, refuses the live
database path as its source, verifies the backup first, restores through the
SQLite API and then applies any newer migrations.

```bash
docker compose stop app
docker compose run --rm app restore /app/data/backups/news-20261125T033000Z.sqlite3 --confirm
docker compose start app
```

Take a fresh backup before a restore. Do not copy a live WAL database with `cp`;
use `backup`.

## Monitoring

Operational state is persisted in SQLite, so it survives restarts:

| Key | Meaning |
| --- | --- |
| `scheduler.started_at` | last successful scheduler start |
| `scheduler.heartbeat` | last heartbeat (should be < 2 minutes old) |
| `scheduler.next_collection_at` | next scheduled collection instant |
| `scheduler.last_collection_at` / `_outcome` | last collection result |
| `scheduler.last_preparation_at` / `_prepared_edition` | last frozen edition |
| `scheduler.last_publication_at` / `_state` | last delivery result |
| `scheduler.last_deadline_at` | last missed-edition sweep |
| `maintenance.last_cleanup_at` | last retention pass |
| `scheduler.last_discord_cleanup_at` | last webhook-message deletion pass |
| `maintenance.last_backup_at` / `_path` | last backup |
| `maintenance.last_restore_at` / `_path` | last restore |

`healthcheck` also reports database reachability, schema version, source health
and heartbeat staleness.

## Homeserver deployment

The owner's homeserver runs this stack from `/srv/homeserver/daily-intelligence`,
registered in `hs` alongside the other services:

```bash
hs up daily-intelligence
hs logs daily-intelligence
hs down daily-intelligence
```

The deployed compose file uses `restart: unless-stopped`, `TZ=Europe/Lisbon`, a
read-only `./config` mount, a writable `./data:/app/data` bind mount, no published
ports and a healthcheck. Secrets stay in the git-ignored `.env` (mode `600`);
`DI__PUBLICATION__ENABLED=true` arms the 07:00 send, and the webhook URL is never
passed on a command line or stored in SQLite. The central homeserver backup
copies `/app/data/news.sqlite3` into the daily restic staging set. Starting the
stack does not resend an edition already marked `published`.

## Recovery rules

- A confirmed delivery is never sent again.
- Retryable failures (connect errors, HTTP 429) retry with bounded exponential
  backoff and `Retry-After`.
- Ambiguous outcomes (uncertain 5xx, read timeouts, lost responses, a crash
  during send) are never auto-resent. Inspect the channel and run
  `reconcile-delivery MESSAGE_ID --status confirmed` (or `failed`) to record the
  operator's decision.
- An edition past the local recovery deadline is marked `missed`; it is not sent
  late by the scheduler. An operator may still publish manually with
  `publish --date YYYY-MM-DD --confirm` if that is deliberate.
