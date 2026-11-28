# Troubleshooting

Start with the local, read-only health check:

```bash
docker compose exec daily-intelligence healthcheck
docker compose exec daily-intelligence healthcheck --json
docker compose logs --tail=200 daily-intelligence
```

## Health states

| State | Meaning | First action |
| --- | --- | --- |
| `ok` | database current, heartbeat fresh, no ambiguous messages | none |
| `degraded` | service works but needs attention | inspect the listed reason |
| `unhealthy` | missing database, schema mismatch, stale heartbeat or low disk | follow the problem text |

`degraded` examples: no heartbeat yet, ambiguous delivery messages, old heartbeat
within the grace window.

## The container exits immediately

```bash
docker compose logs daily-intelligence
docker compose run --rm daily-intelligence validate-config
```

Common causes: invalid YAML, unknown key, a category with no source, an interval
that cannot divide 1440 in wall-clock mode, publication enabled without a
production webhook, or a missing `config/` mount.

## `database does not exist`

The first start creates it. If the data volume was removed or mounted at the
wrong path, `stats`, `backup` and `healthcheck` fail with this message. Confirm:

```bash
docker compose config | grep -A5 volumes
docker compose exec daily-intelligence ls -l /app/data
```

Start the service once (`docker compose up -d`) or run `collect` to migrate.

## Heartbeat is stale

The scheduler writes a heartbeat every minute. A stale heartbeat means the process
is not running or is blocked.

```bash
docker compose ps
docker compose logs --tail=100 daily-intelligence
```

Check for a held lock, a long collection cycle, or a container restart loop. A
manual operation waits up to `storage.lock_timeout_seconds` for its lock; a
scheduled job logs and skips instead.

## Schema version mismatch

The container applies migrations at startup. If `healthcheck` reports a mismatch,
the image is older than the database or the process never reached migration.

```bash
docker compose build
docker compose up -d
docker compose exec daily-intelligence healthcheck
```

Do not edit applied migration files.

## Feed collection failures

```bash
docker compose exec daily-intelligence stats --json
docker compose exec daily-intelligence collect
```

`source_health` records the last status, consecutive failures and error. A single
broken feed does not fail the cycle. Common causes: a publisher changed the URL,
rate limiting (`429`), or a temporary outage. `304 Not Modified` is a success.

To verify endpoints manually, use the explicit live command; it is never part of
the test suite:

```bash
docker compose run --rm daily-intelligence validate-feeds --live
```

## No edition was prepared

Scheduled preparation is armed only when publication is enabled **and** a
production webhook resolves. Check:

```bash
docker compose exec daily-intelligence validate-config
```

Also confirm the service was running at 06:55 Lisbon time. A restart before the
07:00 publication can still prepare and deliver today's edition if it is armed.

## Edition is `missed`

The local recovery deadline (default 12:00) passed before delivery. The scheduler
does not send late automatically. If sending late is deliberate:

```bash
docker compose exec daily-intelligence show-edition 2026-11-27
docker compose run --rm daily-intelligence publish --date 2026-11-27 --confirm
```

## Delivery is ambiguous

Inspect the Discord channel first. Then record the truth:

```bash
docker compose exec daily-intelligence healthcheck --json
docker compose run --rm daily-intelligence reconcile-delivery MESSAGE_ID --status confirmed
docker compose run --rm daily-intelligence reconcile-delivery MESSAGE_ID --status failed
```

Never delete a `sending` row manually. Startup recovery marks it ambiguous for a
reason: the message may already be visible.

## A workflow lock is held

Locks live in `/app/data/locks/*.lock` and are released when the process exits.
A killed process should not leave a stale lock because `flock` is tied to the open
file descriptor. If a command reports a lock timeout, another collection,
preparation, publication or maintenance operation is still running. Wait or
inspect `docker compose ps` and logs; do not delete lock files while a process is
alive.

## Disk is low

`healthcheck` fails below 512 MiB free. Clean raw data and old backups:

```bash
docker compose exec daily-intelligence cleanup --dry-run
docker compose exec daily-intelligence cleanup
docker compose exec daily-intelligence backup
```

Edition snapshots and delivery history are kept unless
`storage.edition_retention_days` is set. Backup rotation keeps the newest
`storage.backup_retention` files.

## Restore refuses to run

`restore` requires `--confirm`, refuses the live database as its source and
verifies the backup first. Stop the service, take a fresh backup, then restore:

```bash
docker compose stop daily-intelligence
docker compose run --rm daily-intelligence backup
docker compose run --rm daily-intelligence restore /app/data/backups/news-YYYYMMDDTHHMMSSZ.sqlite3 --confirm
docker compose start daily-intelligence
```

## Preview is empty

An empty preview can be correct: no collected articles, all stories below the
score threshold, or all stories suppressed by the 7-day history window. Check
`stats`, run `collect`, and inspect `explain-score` for a specific article.

## Logs contain no webhook URL

That is intentional. The logging formatter redacts webhook URLs and tokens. If
you need to confirm which secret resolved, use `validate-config`, which only
reports presence.
