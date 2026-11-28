# Installation

Deployment is one Docker Compose service on a Linux host. The container is
non-root, has no published ports, runs with a read-only root filesystem and keeps
all mutable state in a named volume.

## Prerequisites

| Requirement | Notes |
| --- | --- |
| Linux host | amd64 or arm64; a home server is enough |
| Docker Engine | 24 or newer |
| Docker Compose | 2.24 or newer (`env_file.required` is used) |
| Disk | a few hundred MB for the image plus the SQLite volume |
| Outbound HTTPS | feeds and `discord.com` |
| Inbound ports | none |

The host does not need Python, pip or a virtualenv. Tests and the application run
in the image.

## First install

```bash
git clone git@github.com:ruicdacosta/Personal-News.git
cd Personal-News
cp .env.example .env
chmod 600 .env
```

Edit `.env` only if you are ready to use Discord. Leaving both webhook variables
empty is valid: collection, preview and backups work, publication stays disabled.

Build and validate:

```bash
docker compose build
docker compose run --rm daily-intelligence validate-config
docker compose config --quiet
```

`validate-config` prints the timezone, enabled source/category counts and whether
publication is armed. It exits non-zero if the YAML is invalid or if publication
is enabled without a production webhook.

Start the service:

```bash
docker compose up -d
docker compose logs -f daily-intelligence
```

The container runs `python -m daily_intelligence run` by default. On first start
it creates `/app/data/news.sqlite3`, applies migrations, syncs sources and runs a
catch-up collection. Publication is disabled, so no Discord message is sent.

Check health:

```bash
docker compose ps
docker compose exec daily-intelligence healthcheck
```

The Compose healthcheck runs every five minutes and is read-only. It reports
`ok`, `degraded` (for example, no heartbeat yet or ambiguous messages) or
`unhealthy` (missing database, schema mismatch, stale heartbeat, low disk).

## Arm publication

Only after previews look correct in a private channel:

1. Create a webhook for the real channel and put it in `.env` as
   `DISCORD_WEBHOOK_URL`.
2. Optionally put a separate test webhook in `DISCORD_TEST_WEBHOOK_URL`.
3. Enable publication, either by editing `config/settings.yaml`:

   ```yaml
   publication:
     enabled: true
   ```

   or by adding an environment override to `.env`:

   ```dotenv
   DI__PUBLICATION__ENABLED=true
   ```

4. Recreate the service so the setting is applied:

   ```bash
   docker compose up -d --force-recreate
   docker compose exec daily-intelligence validate-config
   ```

The scheduled prepare and publish jobs stay disabled unless both the flag and a
production webhook are present. An unarmed install never freezes an edition or
writes delivery history.

See `docs/DISCORD_SETUP.md` for the webhook and preview workflow.

## Updates

```bash
git pull --ff-only
docker compose build
docker compose up -d
```

Migrations run automatically at startup. Take a backup before a significant
upgrade:

```bash
docker compose exec daily-intelligence backup
```

## Data and backups

| Path | Contents |
| --- | --- |
| `/app/data/news.sqlite3` | SQLite database (WAL files alongside it) |
| `/app/data/backups/` | verified online snapshots |
| `/app/config/` | read-only YAML mount from the repository |
| `/tmp` | small tmpfs, cleared with the container |

The Compose volume is `daily-intelligence-data`. Do not copy a live WAL database
with `cp`; use `backup` or stop the service first.

```bash
docker compose exec daily-intelligence backup
docker compose exec daily-intelligence cleanup --dry-run
```

See `docs/BACKUP_RESTORE.md`.

## Resource use

One scheduler process, one SQLite connection per operation, four collection
workers (at most two per host), and no browser or model. A small VPS or home
server is sufficient. The container has no inbound listener; only outbound HTTP
and HTTPS are used.

## Uninstall

```bash
docker compose down
docker volume rm daily-intelligence-data   # destructive: deletes the database and backups
```

Remove the repository and `.env` separately. Revoke the Discord webhook if it is
no longer needed.
