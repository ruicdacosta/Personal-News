# Implementation specification — Daily Intelligence v0.1.0

This document is the working contract for the MVP. It is a condensed,
maintainable restatement of the owner's implementation brief; where the brief and
this file disagree, the brief wins and this file must be corrected.

Status: **specification, not a description of finished software.** See
`docs/IMPLEMENTATION_STATUS.md` for what actually exists.

## 1. Mission

Collect news continuously from official RSS/Atom feeds, filter and rank it
deterministically, and publish exactly one morning edition per local day to a
single Discord channel at 07:00 `Europe/Lisbon`. It must run unattended on a
Linux home server with Docker and Docker Compose, with no paid service, no
external AI API and no cloud orchestration.

Non-goals for the MVP: dashboard, web UI, breaking-news alerts, weekly or monthly
editions, full-article scraping, LLM summaries, multi-channel routing, bot
gateway, inbound ports.

## 2. Configuration baseline

| Setting | Default |
| --- | --- |
| Runtime | Python 3.12 |
| Deployment | one Docker container via Compose |
| Storage | SQLite on a persistent local volume |
| Timezone | `Europe/Lisbon` |
| Regular collection | every 180 minutes, aligned to local midnight |
| Extra collection | 06:45 local |
| Preparation | 06:55 local |
| Publication | 07:00 local |
| Discord message cleanup | 07:05 local, just after publication |
| Recovery deadline | 12:00 local, exclusive |
| Output language | English |
| Categories | nine, see §4 |
| Max per category | 4 |
| Max per edition | 32 distinct stories |
| Raw article retention | 90 days |
| Edition metadata retention | indefinite (configurable) |
| Discord layout | one message per edition: short `# News — date` header in content, one coloured embed per category with two-column inline tiles, `NEW`/`UPDATE` badges, thumbnail strip for video stories, shared-grid then description-line fallbacks, small source-health note at the end |
| Article scraping | off |
| Translation | off (`provider: none`), original-language fallback |
| Publication armed | **false** on a fresh install |

Every value is configurable; none is hardcoded. Configuration precedence is
**defaults < YAML < environment**. Secrets come only from the environment or a
mounted secret file, never from tracked YAML. Invalid configuration fails fast
with a precise, actionable error.

## 3. Architecture

```
feeds ──> bounded HTTP fetcher ──> safe parser/normaliser ──> SQLite
                                                                │
                          classification ──> dedup/clustering ──> ranking
                                                                │
                                     immutable edition + delivery outbox
                                                                │
                                          preview (local) ──┬──> Discord webhook
                                                            │
                                          scheduler + startup reconciliation
```

Single process. The scheduler owns periodic work; CLI commands take a
cross-process lock so manual operations cannot interleave with a scheduled one.
Collection, processing, publication and persistence are separately testable, with
clock, HTTP transport and publisher injected.

## 4. Categories

`international`, `portugal`, `politics`, `ai`, `robotics`, `energy`,
`scientific`, `football`, `video_picks`. Each carries display name, order,
enabled flag, colour, feed associations, positive and negative keywords (English
and Portuguese), priority, per-category maximum, score threshold, age limit,
freshness half-life and diversity rules. Shipped caps are even (two or four) so a
theme fills whole two-tile rows; they are ceilings, never quotas. A story appears
in at most one category per edition, and at most once per edition overall.

## 5. Collection and normalisation

- RSS 2.0, RSS variants and Atom, parsed with `feedparser` after a safe-XML
  pre-check that rejects DTDs and external entities.
- Bounded parallelism (4 workers, max 2 per host), per-request timeout, whole-cycle
  deadline, bounded retries with jitter, conditional GET (`ETag`,
  `Last-Modified`), descriptive `User-Agent`, per-source health tracking.
- `304 Not Modified` is success. Conditional headers are persisted only after a
  usable response.
- Response size capped after decompression; redirects bounded; entries per feed
  capped; `Retry-After` honoured.
- URL safety: scheme, host, port and every resolved address checked on each
  request **and** each redirect; private, loopback, link-local, reserved,
  multicast and metadata ranges blocked, IPv4 and IPv6, with DNS-rebinding
  mitigation by pinning the validated address. Credentials are never forwarded
  across redirects. TLS verification is always on.
- Never fetch article pages, images or PDFs.
- HTML is reduced to plain text, Unicode normalised, field lengths bounded,
  Discord Markdown escaped, mentions disabled. External text is data, never
  instructions.
- Stored per occurrence: source-scoped GUID, original and canonical URL, original
  title/description, authors, tags, language, published/updated/first-seen/
  last-seen/collected timestamps with provenance, source type, optional DOI /
  arXiv / preprint metadata. Missing metadata is never fabricated. A missing
  publication time uses first-seen, flagged, and stable across refetches.
- URL canonicalisation: lowercase scheme and host, drop fragment and known
  tracking parameters, normalise default ports; preserve path case, meaningful
  query parameters and signed URLs. The original link is retained for attribution.

## 6. Persistence

SQLite, WAL, foreign keys on, busy timeout, explicit transactions, parameterised
SQL only. HTTP happens outside database transactions. One connection per process
plus a documented file lock. Tables: `sources`, `source_health`, `articles`,
`article_occurrences`, `article_categories`, `article_scores`,
`story_clusters`, `cluster_members`, `story_history`, `collection_runs`,
`editions`, `edition_articles`, `delivery_messages`, `delivery_attempts`,
`operational_state`, `schema_migrations`.

All timestamps UTC in ISO-8601 with `Z`; the local edition date is a separate
`TEXT` field. Edition selection and the outbox are persisted before any send.
Raw articles are pruned after 90 days while edition snapshots and delivery
history survive. Backups use the SQLite online backup API, never a file copy of a
live WAL database.

## 7. Classification, deduplication, ranking

**Classification** combines feed category priors with weighted bilingual phrase
matching over title and description, with word-boundary matching, accent folding,
capped repeated matches, higher title weight, and recorded explanations.
Exclusions run before ranking.

**Deduplication** escalates: source GUID → canonical URL → normalised exact title
→ fuzzy title similarity (RapidFuzz ≥ 92) → TF-IDF cosine on title+description
(≥ 0.85) inside a bounded recent window. Clusters compare against the
representative and key members to avoid transitive chaining. Representative
choice is deterministic. Cross-language duplication is a documented limitation.

**Scoring** (all components in `[0,1]`, weights normalised, non-finite rejected):

```
score = 100 * (0.35*R + 0.25*F + 0.15*Q + 0.15*P + 0.10*D)
F     = 2 ** (-age_hours / half_life_hours)
```

`R` relevance, `F` freshness, `Q` editorial source preference (never truth or
reliability), `P` personal interest, `D` novelty. Default minimum score 40;
half-life 24 h for general news, 72 h for research. Component contributions and
rejection reasons are stored and inspectable via `explain-score`.

**Selection** filters by category enablement, age, score, language policy,
duplicate history (7-day window) and exclusions, then picks greedily by score with
deterministic tie-breakers, at most 2 stories per source per category (configurable,
with recorded fallback reason), at most 4 per category and 32 per edition.
Shipped per-category caps are even (2 or 4) so every theme fills whole two-tile
rows in the digest; they are ceilings, never quotas. Empty categories are omitted.
Quotas are never filled with sub-threshold items.

## 8. Language policy

English preferred; Portuguese sources remain eligible. `original` and
`translated` fields are separate. Translation providers are optional and off by
default; no model download at startup. When translation is unavailable the
original text is shown with a language label. Strict all-English output is not
guaranteed.

## 9. Scheduling and recovery

APScheduler with `Europe/Lisbon`, UTC persistence. Regular slots every 180
minutes from local midnight (00:00, 03:00, … 21:00), plus 06:45 collection, 06:55
preparation, 07:00 publication. Non-divisor intervals are validated or treated as
elapsed-time schedules. Wall-clock slots stay aligned to Lisbon local time
regardless of host timezone; DST transitions must not duplicate or skip jobs.

Startup: validate config, migrate, reconcile state, run a catch-up collection if
stale, then schedule. Missed collections coalesce into one. A restart before the
deadline may deliver today's edition if it is armed and undelivered; a restart at
or after 12:00 records the edition as missed and sends nothing automatically. A
confirmed delivery is never repeated. `SIGTERM` stops scheduling, finishes
bounded in-flight work, persists state and releases locks.

## 10. Digest and Discord delivery

One message per edition: a short header (`# News — <local date>`) in the message
content, then one coloured embed per non-empty category. Each embed holds its
stories as inline fields — two story tiles per row on desktop, one story per tile —
with invisible blank fields filling Discord's third inline slot. Category embeds
deliberately carry no thumbnail so the grid keeps full width; only video cards
carry an image. Each tile carries a `NEW` or `UPDATE` badge, a short category tag,
clickable headline, compact description, source, age and absolute timestamp. YouTube stories use a small strip
of thumbnail cards after the category embeds and are not duplicated. When an
edition cannot fit Discord's field or text budget, the builder shortens metadata,
then tries a shared two-column grid, then falls back to one coloured embed per
category with description lines, with continuation lines overflowing into the
message content instead of adding notifications. Every non-empty category keeps its own embed section. A very small
note at the end (`DI · N healthy · M failed`) reports source health. Discord
controls the exact tile size and may stack inline fields on mobile.

Header: local date only; counts, edition ID, per-source health and degraded
notice were removed from the headline. Each story: clickable headline (compact,
fifty words by default), source, age, preprint marker where relevant, alternate
source links when space allows. The compact description heuristic truncates to
fifty words. Ages are measured from the edition preparation time, except for a
backdated edition whose newest selected article was published later — there the
newest publication time is the reference so ages stay meaningful and non-negative.

Limits enforced: 2,000 characters per message content, 10 embeds per message,
25 fields per embed, 6,000 characters of embed text per message, plus per-field
limits. URLs are validated, Markdown escaped, `allowed_mentions: {"parse": []}`
always set, `wait=true` used to capture message IDs. Webhook URLs never appear in
logs.

**Delivery semantics.** Durable outbox with immutable payloads keyed by edition
and message index. States: `pending → sending → confirmed → deleted`, with
`retryable`, `failed`, `ambiguous`, `skipped`. `sending` is persisted before the HTTP call. A
timeout after transmission, an uncertain 5xx, a lost response or a crash during
send are **ambiguous** and are never auto-resent. Retries are bounded with
exponential backoff and jitter, honour `Retry-After`, and stop before the
deadline. Exactly-once delivery is impossible with Discord webhooks and is not
claimed. Operator reconciliation (`reconcile-delivery`) records audit state.

**Message retention.** A webhook can delete only its own messages. Confirmed
digest messages older than `publication.discord.message_retention_days` (shipped
value 1) are deleted through `DELETE /webhooks/<id>/<token>/messages/<message_id>`
by a daily `discord-cleanup` job at `scheduler.discord_cleanup_time` (07:05, just
after publication) and by the manual `cleanup-messages` command (which
requires `--dry-run` or `--confirm`). A 404 counts as confirmed; successful
deletions become `deleted` in the outbox, failed ones stay `confirmed` for a later
pass. No other Discord content is touched.

## 11. CLI

```
python -m daily_intelligence run
python -m daily_intelligence validate-config
python -m daily_intelligence validate-feeds [--live]
python -m daily_intelligence collect
python -m daily_intelligence preview [--date YYYY-MM-DD]
python -m daily_intelligence publish --date YYYY-MM-DD --confirm
python -m daily_intelligence test-webhook --confirm
python -m daily_intelligence stats [--json]
python -m daily_intelligence healthcheck [--json]
python -m daily_intelligence list-articles [--category ID]
python -m daily_intelligence explain-score ARTICLE_ID
python -m daily_intelligence show-edition YYYY-MM-DD
python -m daily_intelligence reconcile-delivery MESSAGE_ID --status STATUS
python -m daily_intelligence backup
python -m daily_intelligence cleanup [--dry-run]
python -m daily_intelligence cleanup-messages [--dry-run|--confirm]
python -m daily_intelligence restore BACKUP_PATH --confirm
python -m daily_intelligence --version
```

Distinct exit codes for configuration error, runtime error, unhealthy state and
operator refusal. `preview` has no side effects on delivery history. `publish`
requires `--confirm` and an armed, non-test destination.

## 12. Deployment

One Compose service, non-root UID/GID, `no-new-privileges`, dropped capabilities,
`init: true`, bounded stop grace, restart unless stopped, read-only config mount,
named volume for `/app/data`, no published ports, no Docker socket. Healthcheck is
local and read-only; it does not restart the container by itself.

## 13. Testing

Offline, deterministic, temporary databases, injected clock, local fixtures and
mocked HTTP transports. Coverage target 80 % for core logic, with failure paths
weighted above line count. CI runs lint, format check, type check, tests and a
Docker build with least-privilege permissions and no secrets. Live feed
verification is a separate manual command.

## 14. Phases and gates

| Phase | Gate |
| --- | --- |
| 0 | baseline docs, ignore rules, branch |
| 1 | config tests pass, container starts unarmed |
| 2 | mocked fetch tests pass, live inventory recorded |
| 3 | ranking, dedup, clustering and cap tests pass |
| 4 | mock Discord and crash-recovery tests pass |
| 5 | clock, restart, DST and backup tests pass |
| 6 | acceptance matrix and Docker smoke documented |
| 7 | clean diff, handoff documented |

## 15. Deferred

Local translation, LAN-only authenticated dashboard, source management, search,
weekly/monthly editions, DOI enrichment, multi-channel routing, optional local
LLM summaries, breaking news. Nothing in this list may add a port or a container
to the MVP.
