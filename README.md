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
- Classifies into nine categories with bilingual keyword rules, including a
  dedicated Video Picks category for the curated YouTube channels.
- De-duplicates and clusters the same story across outlets.
- Scores each story on relevance, freshness, source preference, personal interest
  and novelty — every component recorded and explainable.
- Freezes one immutable edition per day, with a durable delivery outbox.
- Sends exactly one Discord message per edition: a short header, plus one embed
  per non-empty category, each story summarised in about ten words with its source
  and a safe link. With local preview and explicit reconciliation.

## Digest format

The notification is deliberately compact. A single message carries the edition
header (date, story/category counts, source health) and one embed per category.
Each story line is short enough to scan:

```
**International News**
• [Headline](https://example.com/story) — first ten words of the summary… · Source · 2 h
```

Descriptions are truncated to ten words, the source name and age are kept, and
alternate outlets are added only when the message still fits Discord's limits.
Long editions fall back to shorter descriptions instead of splitting into more
than one notification.

## Sources

- 43 feed sources are configured; a live pass (`validate-feeds --live`) reported
  all of them healthy after the fixes below.
- `windpowermonthly` and `space_com` previously failed because the configured
  endpoints redirected through plain HTTP, which the SSRF policy refuses. They now
  point at the final HTTPS RSS endpoints, and the latest collection reported zero
  failed sources.
- YouTube channels `Le Dessous des Cartes` (ARTE) and `Razão Automóvel` are collected
  through the official YouTube Atom feeds into the `video_picks` category, where
  they appear as short video lines with a clickable link.

## What it deliberately does not do

No dashboard, no inbound ports, no bot gateway yet, no article scraping, no LLM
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
