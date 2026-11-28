# Daily Intelligence

A self-hosted news aggregator that reads official RSS/Atom feeds, filters and
ranks stories deterministically, and publishes one morning edition to Discord at
07:00 `Europe/Lisbon` — from a single Docker container, with no paid services and
no AI API.

> **Status: 0.1.0 in development.** This repository is being built against
> `docs/IMPLEMENTATION_SPEC.md`. Features listed below are the target of this
> release, not a claim about the current commit. `docs/IMPLEMENTATION_STATUS.md`
> is the authoritative progress record.

## What it does

- Polls curated feeds every three hours, plus a pre-dawn catch-up.
- Classifies into eight categories with bilingual keyword rules.
- De-duplicates and clusters the same story across outlets.
- Scores each story on relevance, freshness, source preference, personal interest
  and novelty — every component recorded and explainable.
- Freezes one immutable edition per day, with a durable delivery outbox.
- Sends a header plus one message per non-empty category to a single Discord
  webhook, with local preview and explicit reconciliation.

## What it deliberately does not do

No dashboard, no inbound ports, no bot gateway, no article scraping, no LLM
summaries, no translation by default, no paid dependencies.

## Layout

```
src/daily_intelligence/   application package
config/                   YAML configuration (never contains secrets)
tests/                    offline unit and integration tests
docs/                     specification, architecture, operations
```

## Documentation

| Document | Contents |
| --- | --- |
| `docs/IMPLEMENTATION_SPEC.md` | the contract this code is built against |
| `docs/IMPLEMENTATION_STATUS.md` | progress, decisions, verification evidence |
| `docs/ACCEPTANCE.md` | requirement-by-requirement acceptance matrix |
| `docs/ARCHITECTURE.md` | components, schema, state machines, scheduling |
| `docs/INSTALLATION.md` | Docker deployment on a Linux home server |
| `docs/CONFIGURATION.md` | every setting, default and precedence rule |
| `docs/DISCORD_SETUP.md` | webhook creation, preview, arming, recovery |
| `docs/RSS_SOURCES.md` | verified feed inventory with evidence |
| `docs/RANKING_ALGORITHM.md` | formulas, thresholds, tuning |
| `docs/DELIVERY.md` | edition freezing, payload limits, outbox, retries, recovery |
| `docs/OPERATIONS.md` | scheduler, locks, retention, backup/restore, monitoring |
| `docs/SECURITY.md` | threat model and residual risk |
| `docs/TROUBLESHOOTING.md` | operational runbook |
| `docs/BACKUP_RESTORE.md` | backup and restore procedure |
| `docs/DEVELOPMENT.md` | local development in Docker |
| `docs/TEST_REPORT.md` | actual test and verification results |
| `docs/HANDOFF.md` | current state, owner next steps, known limitations |

## Quick start

Deployment instructions are in `docs/INSTALLATION.md`. In short, once the release
is complete:

```bash
cp .env.example .env          # add webhook URLs privately
docker compose config --quiet
docker compose build
docker compose run --rm daily-intelligence validate-config
docker compose up -d
docker compose logs -f daily-intelligence
```

Publication stays disabled until `publication.enabled: true` is set and a
production webhook secret is present. Preview and collection work without any
Discord credentials.

## License

No license has been chosen yet. Treat this repository as all rights reserved
until the owner adds one.
