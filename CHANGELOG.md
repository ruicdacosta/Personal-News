# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Digest badges: every story tile or video card is labelled `NEW` or `UPDATE`
  from retained story history plus the sticky article revision timestamp.
  Category thumbnails are intentionally omitted because Discord anchors an embed
  thumbnail beside the body and squeezes the two-column grid; video cards keep
  their YouTube thumbnails. Feed parsing still records image metadata from media
  fields, enclosures or the summary `<img>` without fetching article pages. The
  frozen `edition_articles` snapshot stores the badge so `expected_messages()` and
  payload reconciliation stay stable.
- Homeserver deployment note: the long-running scheduler runs from
  `/srv/homeserver/daily-intelligence` as a registered `hs` stack with a 600
  `.env`, bind-mounted SQLite data, no published ports, central restic backup and
  `restart: unless-stopped`. Publication is armed on the server only; the first
  automatic send after deployment was the next 07:00 Europe/Lisbon edition. The
  stack was rebuilt and restarted after this curation: the 07:05 `discord-cleanup`
  job is registered, today's edition was recognised as already published, and no
  existing Discord message was sent or deleted.
- Single-notification Discord digest: one message per edition with a short
  `# News — <date>` header in the message content and a small trailing source-health
  note (`DI · N healthy · M failed`). Preferred layout is one coloured embed per
  category with two-column inline story tiles — a category tag, clickable headline,
  compact fifty-word description, source, age and timestamp — plus invisible blank
  fields that pad each row, followed by a small thumbnail strip for the two YouTube
  stories. Long editions shorten metadata first, then try a shared grid and finally
  one embed per non-empty category, overflowing the earliest categories into the
  content budget instead of sending extra messages. Delivery retries, ambiguity
  handling and outbox behaviour are unchanged.
- The `video_picks` category accepts only its two YouTube sources (`source_only`) and
  keeps just the latest video from each. The diversity fallback no longer re-adds
  stories from sources already at their per-source cap.
- New `video_picks` category and two YouTube channel sources: `le_dessous_des_cartes`
  (Le Dessous des Cartes — ARTE) and `razao_automovel` (Razão Automóvel), fed through
  the official YouTube Atom feeds.
- Repository baseline: ignore rules for secrets and runtime data, implementation
  specification, agent instructions and this changelog.
- Python package `daily_intelligence` with a typed configuration layer: five YAML
  files, strict validation, environment overrides (`DI__SECTION__KEY`), secret
  resolution from environment or mounted files, webhook shape checks and a
  content-derived configuration fingerprint.
- SQLite layer with WAL, foreign keys, explicit transactions, a transactional
  migration runner with checksum verification, online backup, operational state
  and a repository for sources, collection runs and editions.
- Structured JSON/text logging with credential redaction.
- CLI: `validate-config`, `stats`, `healthcheck`, `run` (supervisor shell) and
  `--version`, with stable exit codes.
- Initial configuration content: eight categories with bilingual keywords,
  interest and exclusion rules, ranking parameters and 41 feed sources verified
  on 2026-11-25.
- Multi-stage Dockerfile (runtime and dev targets), hardened Compose service
  (non-root, read-only root filesystem, dropped capabilities, no ports, health
  check, log rotation) and a CI workflow with pinned actions.
- Offline test suite covering configuration, migrations, transactions, backup,
  redaction, timestamps/DST and CLI exit codes.
- Bounded, SSRF-resistant feed fetching: manual redirect validation, DNS pinning
  with the original `Host` header and TLS SNI, decompressed size cap, bounded
  jittered retries, `Retry-After`, conditional `ETag`/`Last-Modified` requests
  and a per-cycle monotonic deadline.
- Safe RSS 2.0, Atom and RSS 1.0 (RDF) parsing with DTD/entity rejection,
  Unicode normalisation, identifier extraction (DOI/arXiv), entry caps and
  tolerant handling of salvaged malformed documents.
- Article normalisation: canonical URLs with tracking-parameter removal,
  title/content hashes, language validation, publication-time provenance
  (`feed`, `updated`, `first_seen`, `future_rejected`) and per-feed duplicate
  collapse.
- Collection orchestration with bounded per-host concurrency, isolated per-source
  failures, source health tracking (success, failure, `304` unchanged) and a
  persisted run record.
- Repository support for articles, occurrences, revision detection and a
  deterministic article listing.
- CLI: `collect`, `validate-feeds` (offline by default, `--live` for manual
  verification) and `list-articles`.
- `docs/RSS_SOURCES.md`: verified inventory of 41 feeds, rejected candidates and
  known endpoint quirks.
- Deterministic classification: feed-category priors plus weighted, bilingual,
  accent-insensitive phrase matching, negative keywords, global exclusions and
  stored explanations.
- Scoring with normalised weights over relevance, freshness, editorial source
  preference, personal interest and novelty; component values and reasons are
  persisted.
- Story clustering by canonical URL, exact title, RapidFuzz title similarity and
  pure-Python TF-IDF cosine, with bounded member comparison and deterministic
  cluster ids and representatives.
- Greedy selection with per-category, per-source and per-edition caps, history
  suppression, one appearance per story and an auditable diversity fallback.
- `explain-score` CLI command and `docs/RANKING_ALGORITHM.md`.
- Immutable edition freezing: deterministic edition ids, per-story snapshots,
  history rows, source-health counts and an outbox persisted before any send.
- Discord payload builder with Markdown escaping, safe links, alternate-source
  links, header/category layout and enforced content, embed-count and embed-text
  limits.
- Injectable Discord webhook client classifying confirmed, retryable, ambiguous
  and failed outcomes; `allowed_mentions` disabled and `wait=true` used.
- Durable delivery outbox with payload hashes, bounded exponential backoff,
  `Retry-After`, crash recovery that marks interrupted sends ambiguous, and
  operator reconciliation.
- `preview`, `publish`, `test-webhook`, `show-edition` and `reconcile-delivery`
  CLI commands; preview never writes delivery history and publishing requires
  `--confirm`.
- `docs/DELIVERY.md`: edition freezing, payload limits, delivery states, retries
  and recovery.
- APScheduler-backed `run` process with Lisbon wall-clock collection, preparation,
  publication, deadline, heartbeat and maintenance jobs; schedule definitions are
  rebuilt from configuration at every start.
- DST-safe schedule resolution through `zoneinfo`, with instant deduplication and
  an elapsed-interval collection mode.
- Startup reconciliation: interrupted-delivery recovery, missed-edition marking,
  stale-data catch-up and an idempotent delivery decision.
- Armed-only scheduled preparation and publication: an installation without a
  production webhook never freezes an edition or writes delivery history.
- Per-operation advisory locks (`collection`, `preparation`, `publication`,
  `maintenance`) so manual commands and scheduled jobs cannot overlap.
- Conservative retention: raw articles, story history, collection runs and empty
  clusters are pruned; edition snapshots and delivery history are kept unless
  `storage.edition_retention_days` is set explicitly.
- Online SQLite backup with integrity/schema verification and bounded backup
  rotation; verified restore through the SQLite backup API, gated by `--confirm`.
- CLI: `backup`, `cleanup [--dry-run]` and `restore BACKUP_PATH --confirm`.
- `docs/OPERATIONS.md`: schedule, lifecycle, locks, retention, backup/restore,
  monitoring and recovery rules.
- Environment overrides for nested ranking settings
  (`DI__RANKING__...`) now merge into `ranking.yaml`, matching the documented
  defaults < YAML < environment precedence.
- Complete operator documentation set: architecture, installation,
  configuration, Discord setup, security review, troubleshooting, backup/restore,
  acceptance matrix, test report and handoff.
- Automatic Discord message cleanup: `DiscordWebhook.delete()` uses the webhook
  message-delete endpoint, `cleanup-messages [--dry-run|--confirm]` reports or
  deletes confirmed messages older than
  `publication.discord.message_retention_days` (default 7), a `discord-cleanup`
  job runs daily at 03:45 Lisbon time, and deleted messages are marked `deleted`
  locally so they are never retried.
- Portuguese News is now PT-only: added `cnn_portugal` and removed the
  English-language `the_portugal_news` and `portugal_resident` feeds. Disabled
  sources no longer contribute articles to new editions (history and frozen
  editions are unaffected).
- Broader Robotics coverage: added `techcrunch_robotics` and
  `robotics_automation_news`, with expanded EN/PT keywords for humanoids,
  robotaxis, autonomy, perception, path planning and manipulation.
- Replaced `nature` with `science_org_news`: Nature now serves an HTML challenge
  to the container, which the safe XML parser refuses.

### Changed

- The feed inventory was curated to 22 enabled sources. International and Portugal
  now use established outlets (BBC, Guardian, The Economist; RTP, Público,
  Observador, CNN Portugal, ECO, Dinheiro Vivo, Visão) and a smaller high-signal
  specialist set remains for AI, Robotics, Energy and Scientific research. Long-tail
  niche feeds were removed. A live pass on 2026-11-30 reported all 22 sources
  healthy; Jornal de Notícias and `o JOGO` were not added because no usable RSS
  endpoint could be found.
- Space was replaced by Football (category 7, `FOOT` tag, two stories per edition,
  at most one per source), sourced from A Bola, Record and Maisfutebol.
- Discord message retention changed from seven days to one day, and the automatic
  cleanup now runs at `scheduler.discord_cleanup_time` (07:05 Lisbon time, just
  after the 07:00 publication) instead of a hardcoded 03:45. Existing messages are
  left for the scheduler to delete; no manual production deletion was performed.
- Per-category story caps are now even: International 2, Portugal 4, Politics 2,
  AI 2, Robotics 4, Energy 2, Scientific 2, Football 2 and Video Picks 2. Every
  category therefore fills whole two-tile rows without a half-empty line. The
  global eligibility floor drops from 55 to 40 so those ceilings are reachable;
  caps remain ceilings and the best-scoring stories are still chosen first.
- The preferred digest layout is now one coloured embed per category, each with
  its stories as two-column inline tiles (two per row on desktop), instead of one
  embed "square" per story or a single shared grid split by Discord's field limit.
  Invisible blank fields fill Discord's third inline slot. YouTube stories keep a
  separate thumbnail strip so their images remain visible and are not repeated.
  Discord limits now include 10 embeds and 25 fields per embed.
- International News and Politics and Economics now follow a policy split:
  elections, diplomacy, sanctions, government/EU decisions, rates, inflation and
  trade route to Politics and Economics; International keeps conflict,
  humanitarian, society and culture stories without a policy angle. World feeds
  are also associated with `politics` so they can supply that category.
- In the single-message fallback layout every non-empty category keeps its own
  embed section; a category is never reduced to plain-text overflow while others
  get embeds. Shortening styles now drop description words and alternates first,
  preserving source and age until the final fallbacks.
- Age labels for backdated editions use the newest selected publication time as
  their reference instead of the edition preparation time, so a catch-up edition
  no longer shows a misleading `1 min` for articles published later.

### Fixed

- Story descriptions were capped at thirty words but the digest could silently
  drop to ten; the default and preferred style now keep fifty words when the
  edition fits, then shorten metadata through a graded fallback ladder.
