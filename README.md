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
- Sends exactly one Discord message per edition: a short `# News — date` header,
  then one coloured embed per category with two-column story tiles (one story per
  tile) and a separate thumbnail strip for videos. Blank inline fields pad each
  row. Each story is summarised in about thirty words. With local preview and
  explicit reconciliation.
- Deletes its own digest messages older than seven days through a daily cleanup
  job, with a `--dry-run`/`--confirm` manual command.

## Digest format

The notification is deliberately compact. A single message carries a short header
and one coloured embed per category. Inside each embed the stories are inline
tiles in a two-column grid (one story per tile; two per row on desktop); invisible
blank fields fill Discord's third inline slot so the tiles read as pairs. Because
each category owns an embed, no theme shares a line with the previous one. Each
tile shows a category tag, a clickable headline, a compact summary, the source,
age and an absolute timestamp. Shipped per-category caps are even (two or four
stories), so every theme fills whole rows. The two YouTube stories use a small
thumbnail strip after the category embeds so their `hqdefault` images survive;
they are never duplicated as tiles. Very large editions shorten metadata first,
then fall back to a shared two-column grid and finally to one embed per category
with continuation lines overflowing into the message content — every non-empty
category still gets its own section. A very small note at the end reports source
health (`DI · N healthy · M failed`).

```
# News — 2026-11-28

INTL · [Headline](https://example.com/story)
first thirty words of the summary… · Source · 2 h · 2026-11-28T06:00:00Z
```

Each story is summarised in at most thirty words, keeping the source, age and
timestamp; alternate outlets are added only when the tile still fits. Discord
controls the exact tile width and may stack the fields on mobile. Nothing is ever
split into a second notification.

## Sources

- 44 feed sources are configured; a live pass (`validate-feeds --live`) reported
  all of them healthy after the changes below.
- Portuguese News is PT-only (RTP, Observador, Público, ECO, Dinheiro Vivo and
  CNN Portugal); the two English-language feeds were removed. Policy stories
  (elections, diplomacy, rates, inflation, trade) route to Politics and Economics,
  while International keeps conflict, humanitarian and society stories.
- Robotics and Autonomous Systems gained two more feeds and a wider EN/PT
  autonomy vocabulary. `nature` was replaced by `science_org_news` after it began
  serving an HTML challenge to the container.
- `windpowermonthly` and `space_com` previously failed because the configured
  endpoints redirected through plain HTTP, which the SSRF policy refuses. They now
  point at the final HTTPS RSS endpoints, and the latest collection reported zero
  failed sources.
- YouTube channels `Le Dessous des Cartes` (ARTE) and `Razão Automóvel` are collected
  through the official YouTube Atom feeds into the `video_picks` category. The
  latest video from each channel appears as a Video Picks card with a clickable
  link and a YouTube thumbnail.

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
